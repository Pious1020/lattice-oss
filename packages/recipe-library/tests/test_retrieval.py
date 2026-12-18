from __future__ import annotations

import operator
import os
import sqlite3

import pytest

import recipe_library.retrieval as retrieval_module
from recipe_library import (
    CompatibilitySignature,
    RecipeFeatureConfig,
    RecipeQuery,
    RecipeRetriever,
    RecipeStore,
    hand_authored_fixtures,
)

from helpers import admitted_decision, approved_recipe, proof_for


def _admit(store: RecipeStore, recipe, suffix: str) -> None:
    store.put_quarantined(recipe)
    claim, bundle = proof_for(
        recipe,
        validation_id=f"val-{suffix}",
        generation_id=f"gen-{suffix}",
    )
    store.persist_measured_pass(
        recipe.recipe_id,
        decision=admitted_decision(recipe),
        claim=claim,
        bundle=bundle,
    )


def _query() -> RecipeQuery:
    return RecipeQuery(
        part_family="enclosure",
        required_features=("rectangular_prism",),
        required_processes=("additive",),
        parameters={"height_mm": 20.0, "length_mm": 40.0, "width_mm": 30.0},
    )


def test_retrieval_default_off_does_not_even_read_store(tmp_path) -> None:
    store = RecipeStore(tmp_path)
    (store.records_dir / "unexpected.txt").write_text("corrupt", encoding="utf-8")
    result = RecipeRetriever(store).retrieve(_query())
    assert result.feature_disabled
    assert result.candidates == ()


def test_retrieval_excludes_quarantine_and_rejected_records(tmp_path) -> None:
    store = RecipeStore(tmp_path)
    store.put_quarantined(hand_authored_fixtures()[0])
    result = RecipeRetriever(store, feature=RecipeFeatureConfig(enabled=True)).retrieve(_query())
    assert not result.feature_disabled
    assert result.candidates == ()


def test_structured_compatibility_ranking_is_deterministic(tmp_path) -> None:
    store = RecipeStore(tmp_path)
    exact = approved_recipe("rcp-rank-exact", display_name="ZZZ prose is ignored")
    extra = approved_recipe(
        "rcp-rank-extra",
        display_name="AAA prose is ignored",
        compatibility=CompatibilitySignature(
            part_family="enclosure",
            interface_kinds=("planar_mount",),
            features=("rectangular_prism", "vented"),
            processes=("additive",),
        ),
    )
    wrong_family = approved_recipe(
        "rcp-rank-plate",
        compatibility=CompatibilitySignature(
            part_family="plate",
            features=("rectangular_prism",),
            processes=("additive",),
        ),
    )
    _admit(store, extra, "rank-extra")
    _admit(store, exact, "rank-exact")
    _admit(store, wrong_family, "rank-plate")

    retriever = RecipeRetriever(store, feature=RecipeFeatureConfig(enabled=True))
    first = retriever.retrieve(_query())
    second = retriever.retrieve(_query())
    assert first == second
    assert [item.recipe_id for item in first.candidates] == [
        "rcp-rank-exact",
        "rcp-rank-extra",
    ]
    assert first.candidates[0].compatibility_score > first.candidates[1].compatibility_score


def test_ties_use_explicit_recipe_id_not_filename_or_display_name(tmp_path) -> None:
    store = RecipeStore(tmp_path)
    recipe_b = approved_recipe("rcp-tie-b", display_name="Appears first alphabetically")
    recipe_a = approved_recipe("rcp-tie-a", display_name="ZZZ")
    _admit(store, recipe_b, "tie-b")
    _admit(store, recipe_a, "tie-a")
    result = RecipeRetriever(store, feature=RecipeFeatureConfig(enabled=True)).retrieve(_query())
    assert [item.recipe_id for item in result.candidates] == ["rcp-tie-a", "rcp-tie-b"]


def test_parameter_incompatibility_removes_candidate(tmp_path) -> None:
    store = RecipeStore(tmp_path)
    recipe = approved_recipe("rcp-bounded")
    _admit(store, recipe, "bounded")
    query = RecipeQuery(
        part_family="enclosure",
        required_features=("rectangular_prism",),
        required_processes=("additive",),
        parameters={"height_mm": 999.0, "length_mm": 40.0, "width_mm": 30.0},
    )
    result = RecipeRetriever(store, feature=RecipeFeatureConfig(enabled=True)).retrieve(query)
    assert result.candidates == ()


def _admitted_for_database(tmp_path, recipe, suffix: str):
    store = RecipeStore(tmp_path / f"store-{suffix}")
    _admit(store, recipe, suffix)
    return next(item for item in store.list() if item.recipe_id == recipe.recipe_id)


def _write_candidate_database(path, rows) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE recipes (
                recipe_json TEXT NOT NULL,
                intent_description TEXT,
                tags TEXT,
                pass_count INTEGER,
                fail_count INTEGER,
                is_default INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        connection.executemany(
            """
            INSERT INTO recipes (
                recipe_json,
                intent_description,
                tags,
                pass_count,
                fail_count,
                is_default
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (record.model_dump_json(), intent, tags, passes, fails, is_default)
                for record, intent, tags, passes, fails, is_default in rows
            ],
        )


def test_retrieve_candidates_ranks_four_hole_bracket_first(
    tmp_path, monkeypatch
) -> None:
    bracket = _admitted_for_database(
        tmp_path,
        approved_recipe(
            "rcp-four-hole-bracket", display_name="Four Hole Mounting Bracket"
        ),
        "four-hole-bracket",
    )
    enclosure = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-generic-enclosure", display_name="Generic Enclosure"),
        "generic-enclosure",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (
                bracket,
                "Bracket with four mounting holes",
                "bracket,mounting,hole,4",
                5,
                0,
                0,
            ),
            (enclosure, "Generic electronics enclosure", "enclosure", 5, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    result = retrieval_module.retrieve_candidates(
        "bracket with four mounting holes",
        ["height_mm", "length_mm", "width_mm"],
        limit=2,
    )

    assert [record.recipe_id for record in result] == [
        "rcp-four-hole-bracket",
        "rcp-generic-enclosure",
    ]


def test_retrieve_candidates_excludes_missing_exact_required_parameter(
    tmp_path, monkeypatch
) -> None:
    complete = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-interface-complete", display_name="Interface Candidate"),
        "interface-complete",
    )
    partial_recipe = approved_recipe(
        "rcp-interface-partial", display_name="Interface Candidate"
    )
    partial_recipe = partial_recipe.model_copy(
        update={
            "parameters": tuple(
                parameter
                for parameter in partial_recipe.parameters
                if parameter.key != "width_mm"
            )
        }
    )
    partial = _admitted_for_database(
        tmp_path, partial_recipe, "interface-partial"
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (complete, "Interface candidate", "interface", 5, 0, 0),
            (partial, "Interface candidate", "interface", 5, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    result = retrieval_module.retrieve_candidates(
        "interface candidate", ["width_mm"]
    )

    assert [record.recipe_id for record in result] == ["rcp-interface-complete"]


def test_retrieve_candidates_penalizes_fail_count(tmp_path, monkeypatch) -> None:
    reliable = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-reliable-bracket", display_name="Four Hole Bracket"),
        "reliable-bracket",
    )
    failing = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-failing-bracket", display_name="Four Hole Bracket"),
        "failing-bracket",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (failing, "Four hole mounting bracket", "bracket,hole", 5, 3, 0),
            (reliable, "Four hole mounting bracket", "bracket,hole", 5, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    result = retrieval_module.retrieve_candidates(
        "four hole mounting bracket", ["height_mm"], limit=2
    )

    assert [record.recipe_id for record in result] == [
        "rcp-reliable-bracket",
        "rcp-failing-bracket",
    ]


def test_retrieve_candidates_zero_match_prefers_default(
    tmp_path, monkeypatch
) -> None:
    default = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-default-template", display_name="Default Enclosure"),
        "default-template",
    )
    reliable = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-reliable-enclosure", display_name="Reliable Enclosure"),
        "reliable-enclosure",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (
                default,
                "Default enclosure CAD models additive manufacturing prototyping "
                "design-for-manufacturing",
                "default,template,cad-model,3d-printing,design-for-manufacturing",
                1,
                3,
                1,
            ),
            (
                reliable,
                "Reliable enclosure CAD models additive manufacturing prototyping "
                "design-for-manufacturing",
                "enclosure,cad-model,3d-printing,design-for-manufacturing",
                20,
                0,
                0,
            ),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    result = retrieval_module.retrieve_candidates(
        "additive manufacturing prototyping 3d-printing CAD-model models "
        "design-for-manufacturing gyroscopic turbine impeller",
        ["height_mm"],
        limit=1,
    )

    assert [record.recipe_id for record in result] == ["rcp-default-template"]


def test_retrieve_candidates_missing_database_returns_empty(
    tmp_path, monkeypatch
) -> None:
    database = tmp_path / "missing.db"
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    assert retrieval_module.retrieve_candidates("bracket", []) == []
    assert not database.exists()


def test_token_weight_cache_returns_isolated_counters() -> None:
    first = retrieval_module._token_weights("four-hole bracket", expand=True)
    expected = first.copy()
    first.clear()
    first["cache_poison"] = 1

    second = retrieval_module._token_weights("four-hole bracket", expand=True)

    assert second == expected
    assert "cache_poison" not in second


def test_tokenizer_normalizes_quantity_compounds_and_edge_notation() -> None:
    for brief in ("four holes", "4-hole", "FOUR_HOLES", "FourHole"):
        assert retrieval_module._token_weights(brief, expand=True)["4_hole"] >= 1.5

    notation = retrieval_module._token_weights(
        "BRÁCKET with Ø4 holes Φ8 ϕ12 × 10", expand=True
    )
    assert {
        "bracket",
        "diameter",
        "4",
        "4_hole",
        "8",
        "12",
        "x",
        "10",
    } <= set(notation)

    nouns = retrieval_module._token_weights("spring housing mounting", expand=True)
    assert "spr" not in nouns
    assert "hous" not in nouns
    assert {"spring", "housing", "mount"} <= set(nouns)


def test_quantity_words_digits_and_bounded_hole_modifiers_are_canonical() -> None:
    expected_quantities = (
        (0, "zero"),
        (1, "one"),
        (2, "two"),
        (3, "three"),
        (4, "four"),
        (5, "five"),
        (6, "six"),
        (7, "seven"),
        (8, "eight"),
        (9, "nine"),
        (10, "ten"),
        (11, "eleven"),
        (12, "twelve"),
    )
    for index, word in expected_quantities:
        canonical = f"{index}_hole"
        assert canonical in retrieval_module._token_weights(f"{word} holes")
        assert canonical in retrieval_module._token_weights(f"{index}-hole")

    modified = retrieval_module._token_weights(
        "six countersunk mounting holes", expand=True
    )
    assert "6_hole" in modified
    unrelated = retrieval_module._token_weights(
        "six decorative bracket arms with mounting holes", expand=True
    )
    assert "6_hole" not in unrelated
    too_many_modifiers = retrieval_module._token_weights(
        "six countersunk mounting threaded holes", expand=True
    )
    assert "6_hole" not in too_many_modifiers
    assert "4_hole" in retrieval_module._token_weights(
        "four M4 mounting holes", expand=True
    )
    metric_pitch = retrieval_module._token_weights(
        "four M4x0.7 holes and four M4×0,7 mounting holes", expand=True
    )
    assert "4_hole" in metric_pitch
    assert "7_hole" not in metric_pitch
    assert "4_hole" not in retrieval_module._token_weights(
        "4 mm hole", expand=True
    )
    numbered_fastener = retrieval_module._token_weights(
        "four #8 mounting holes", expand=True
    )
    assert "4_hole" in numbered_fastener
    assert "8_hole" not in numbered_fastener
    threaded_numbered_fastener = retrieval_module._token_weights(
        "four #8-32 threaded holes", expand=True
    )
    assert "4_hole" in threaded_numbered_fastener
    assert "8_hole" not in threaded_numbered_fastener
    assert "8_hole" not in retrieval_module._token_weights(
        "#8 mounting holes", expand=True
    )
    for embedded in ("C#8 clearance holes", "c#8 clearance holes"):
        assert "8_hole" not in retrieval_module._token_weights(
            embedded, expand=True
        )
    dotted_number = retrieval_module._token_weights(
        "four No. 6 clearance holes", expand=True
    )
    assert "4_hole" in dotted_number
    assert "6_hole" not in dotted_number
    assert "not_6_hole" not in dotted_number
    negated_count = retrieval_module._token_weights(
        "four holes, not six mounting holes", expand=True
    )
    assert "4_hole" in negated_count
    assert "not_6_hole" in negated_count
    assert "6_hole" not in negated_count
    for negator in ("no", "without"):
        direct_negation = retrieval_module._token_weights(
            f"{negator} six holes", expand=True
        )
        assert "not_6_hole" in direct_negation
        assert "6_hole" not in direct_negation
    for multiplier_notation in (
        "4x M4 mounting holes",
        "4 × M4 mounting holes",
        "4 x M4x0.7 mounting holes",
        "4X#8 clearance holes",
        "4x holes",
    ):
        assert "4_hole" in retrieval_module._token_weights(
            multiplier_notation, expand=True
        )
    assert "4_hole" not in retrieval_module._token_weights(
        "4x10 mm holes", expand=True
    )


def test_positive_bracket_match_does_not_use_default_fallback(
    tmp_path, monkeypatch
) -> None:
    bracket = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-rare-bracket", display_name="Bracket"),
        "rare-bracket",
    )
    default = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-verbose-default", display_name="Default Enclosure"),
        "verbose-default",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (
                bracket,
                "bracket additive rectangular prism prototype",
                "bracket,prototype,fixture,mechanical,additive",
                1,
                0,
                0,
            ),
            (default, "default enclosure", "default,template", 100, 0, 1),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    result = retrieval_module.retrieve_candidates("bracket", ["height_mm"], limit=1)

    assert [record.recipe_id for record in result] == ["rcp-rare-bracket"]


def test_explicit_process_family_excludes_incompatible_default(
    tmp_path, monkeypatch
) -> None:
    additive = _admitted_for_database(
        tmp_path,
        approved_recipe(
            "rcp-additive-default",
            display_name="Additive Default",
            compatibility=CompatibilitySignature(
                part_family="enclosure",
                features=("rectangular_prism",),
                processes=("additive",),
            ),
        ),
        "additive-default",
    )
    subtractive = _admitted_for_database(
        tmp_path,
        approved_recipe(
            "rcp-subtractive-specific",
            display_name="Subtractive Specific",
            compatibility=CompatibilitySignature(
                part_family="enclosure",
                features=("rectangular_prism",),
                processes=("subtractive",),
            ),
        ),
        "subtractive-specific",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (additive, "generic recipe", "default,template", 100, 0, 1),
            (subtractive, "generic recipe", "fixture", 1, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    first = retrieval_module.retrieve_candidates("CNC machining", [], limit=1)
    second = retrieval_module.retrieve_candidates("CNC machining", [], limit=1)

    assert first == second
    assert [record.recipe_id for record in first] == [
        "rcp-subtractive-specific"
    ]


def test_process_family_detection_stays_conservative() -> None:
    assert retrieval_module._process_families(
        ("3d", "model", "machine", "print", "turning")
    ) == frozenset()
    assert retrieval_module._process_families(("cnc_machining",)) == frozenset(
        {"subtractive"}
    )
    assert retrieval_module._process_families(
        ("additive", "subtractive")
    ) == frozenset({"additive", "subtractive"})
    assert retrieval_module._query_process_constraints(
        "additive or subtractive"
    ) == (frozenset({"additive", "subtractive"}), frozenset(), False)
    assert retrieval_module._query_process_constraints(
        "without additive or subtractive"
    ) == (frozenset(), frozenset({"additive", "subtractive"}), False)
    assert retrieval_module._query_process_constraints(
        "without the use of CNC machining"
    ) == (frozenset(), frozenset({"subtractive"}), False)
    assert retrieval_module._query_process_constraints(
        "not only CNC machining but also 3D printing"
    ) == (
        frozenset({"additive", "subtractive"}),
        frozenset(),
        True,
    )
    assert retrieval_module._query_process_constraints(
        "no preference for CNC machining"
    ) == (frozenset(), frozenset(), False)
    assert retrieval_module._query_process_constraints(
        "no preference on color but CNC machining required"
    ) == (frozenset({"subtractive"}), frozenset(), False)
    assert retrieval_module._query_process_constraints(
        "no preference for CNC machining and use additive"
    ) == (frozenset({"additive"}), frozenset(), False)
    assert retrieval_module._query_process_constraints(
        "without CNC machining and use additive"
    ) == (frozenset({"additive"}), frozenset({"subtractive"}), False)
    assert retrieval_module._query_process_constraints(
        "without additive and the use of CNC machining"
    ) == (frozenset(), frozenset({"additive", "subtractive"}), False)
    assert retrieval_module._query_process_constraints(
        "without additive then CNC machining"
    ) == (frozenset({"subtractive"}), frozenset({"additive"}), False)


def test_negated_process_family_excludes_prohibited_default(
    tmp_path, monkeypatch
) -> None:
    additive = _admitted_for_database(
        tmp_path,
        approved_recipe(
            "rcp-negation-additive",
            compatibility=CompatibilitySignature(
                part_family="enclosure",
                features=("rectangular_prism",),
                processes=("additive",),
            ),
        ),
        "negation-additive",
    )
    subtractive = _admitted_for_database(
        tmp_path,
        approved_recipe(
            "rcp-negation-subtractive",
            compatibility=CompatibilitySignature(
                part_family="enclosure",
                features=("rectangular_prism",),
                processes=("subtractive",),
            ),
        ),
        "negation-subtractive",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (subtractive, "generic recipe", "default,template", 100, 0, 1),
            (additive, "generic recipe", "fixture", 1, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    result = retrieval_module.retrieve_candidates(
        "bracket for 3D printing without CNC machining", [], limit=2
    )

    assert [record.recipe_id for record in result] == ["rcp-negation-additive"]


def test_staged_processes_require_a_dual_process_recipe(
    tmp_path, monkeypatch
) -> None:
    additive = _admitted_for_database(
        tmp_path,
        approved_recipe(
            "rcp-staged-additive",
            compatibility=CompatibilitySignature(
                part_family="enclosure",
                features=("rectangular_prism",),
                processes=("additive",),
            ),
        ),
        "staged-additive",
    )
    dual_process = _admitted_for_database(
        tmp_path,
        approved_recipe(
            "rcp-staged-dual",
            compatibility=CompatibilitySignature(
                part_family="enclosure",
                features=("rectangular_prism",),
                processes=("additive", "subtractive"),
            ),
        ),
        "staged-dual",
    )
    unknown_process = _admitted_for_database(
        tmp_path,
        approved_recipe(
            "rcp-staged-unknown",
            compatibility=CompatibilitySignature(
                part_family="enclosure",
                features=("rectangular_prism",),
                processes=("laser_cutting",),
            ),
        ),
        "staged-unknown",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (additive, "generic recipe", "default,template", 100, 0, 1),
            (unknown_process, "generic recipe", "default,template", 100, 0, 1),
            (dual_process, "generic recipe", "fixture", 1, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    result = retrieval_module.retrieve_candidates(
        "3D printing followed by CNC machining", [], limit=2
    )

    assert [record.recipe_id for record in result] == ["rcp-staged-dual"]


def test_quantity_compound_distinguishes_four_from_two_hole_bracket(
    tmp_path, monkeypatch
) -> None:
    four_hole = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-four-hole", display_name="Four Hole Bracket"),
        "quantity-four-hole",
    )
    two_hole = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-two-hole", display_name="Two Hole Bracket"),
        "quantity-two-hole",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (two_hole, "Two hole bracket", "2-hole,bracket", 100, 0, 0),
            (four_hole, "Four hole bracket", "4-hole,bracket", 1, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    brief = "4-hole mounting wall bracket fixture support plate"
    stored = retrieval_module._load_stored_recipes(database)
    scores = retrieval_module._semantic_scores(
        retrieval_module._token_weights(brief, expand=True), stored
    )
    score_by_id = {
        candidate.record.recipe_id: score
        for candidate, score in zip(stored, scores, strict=True)
    }
    assert score_by_id["rcp-two-hole"] == 0.0

    first = retrieval_module.retrieve_candidates(brief, [], limit=2)
    second = retrieval_module.retrieve_candidates(brief, [], limit=2)

    assert first == second
    assert [record.recipe_id for record in first] == [
        "rcp-four-hole",
        "rcp-two-hole",
    ]


def test_negated_hole_quantity_excludes_prohibited_candidate(
    tmp_path, monkeypatch
) -> None:
    four_hole = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-negated-four-hole", display_name="Four Holes"),
        "negated-four-hole",
    )
    six_hole = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-negated-six-hole", display_name="Six Holes"),
        "negated-six-hole",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (six_hole, "Six hole bracket", "6-hole,bracket", 100, 0, 0),
            (four_hole, "Four hole bracket", "4-hole,bracket", 1, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)
    stored = retrieval_module._load_stored_recipes(database)

    for brief in ("four holes, not six holes", "not six holes"):
        scores = retrieval_module._semantic_scores(
            retrieval_module._token_weights(brief, expand=True), stored
        )
        score_by_id = {
            candidate.record.recipe_id: score
            for candidate, score in zip(stored, scores, strict=True)
        }
        assert score_by_id["rcp-negated-six-hole"] == 0.0

    result = retrieval_module.retrieve_candidates(
        "four holes, not six holes for a bracket", [], limit=2
    )
    assert [record.recipe_id for record in result] == ["rcp-negated-four-hole"]

    six_only = [
        candidate
        for candidate in stored
        if candidate.record.recipe_id == "rcp-negated-six-hole"
    ]
    monkeypatch.setattr(
        retrieval_module, "_load_stored_recipes", lambda path: six_only
    )
    assert retrieval_module.retrieve_candidates("not six holes", []) == []


def test_candidate_negated_hole_quantity_rejects_positive_query(
    tmp_path, monkeypatch
) -> None:
    without_six = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-without-six-hole", display_name="Generic Bracket"),
        "without-six-hole",
    )
    six_hole = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-positive-six-hole", display_name="Generic Bracket"),
        "positive-six-hole",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (
                without_six,
                "Bracket without six holes",
                "bracket",
                100,
                0,
                0,
            ),
            (six_hole, "Six hole bracket", "6-hole,bracket", 1, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)
    brief = "six-hole bracket"
    stored = retrieval_module._load_stored_recipes(database)
    scores = retrieval_module._semantic_scores(
        retrieval_module._token_weights(brief, expand=True), stored
    )
    score_by_id = {
        candidate.record.recipe_id: score
        for candidate, score in zip(stored, scores, strict=True)
    }

    assert score_by_id["rcp-without-six-hole"] == 0.0
    assert [
        record.recipe_id
        for record in retrieval_module.retrieve_candidates(brief, [], limit=2)
    ] == ["rcp-positive-six-hole"]


def test_metric_thread_and_multiplier_preserve_explicit_hole_quantity(
    tmp_path, monkeypatch
) -> None:
    four_hole = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-four-m4-hole", display_name="Four M4 Holes"),
        "quantity-four-m4-hole",
    )
    two_hole = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-two-m4-hole", display_name="Two M4 Holes"),
        "quantity-two-m4-hole",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (two_hole, "Two M4x0.7 mounting holes", "bracket", 100, 0, 0),
            (four_hole, "Four M4x0.7 mounting holes", "bracket", 1, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    brief = "4x M4×0.7 mounting holes for a wall bracket"
    stored = retrieval_module._load_stored_recipes(database)
    scores = retrieval_module._semantic_scores(
        retrieval_module._token_weights(brief, expand=True), stored
    )
    score_by_id = {
        candidate.record.recipe_id: score
        for candidate, score in zip(stored, scores, strict=True)
    }

    assert score_by_id["rcp-two-m4-hole"] == 0.0
    assert [
        record.recipe_id
        for record in retrieval_module.retrieve_candidates(brief, [], limit=2)
    ] == ["rcp-four-m4-hole", "rcp-two-m4-hole"]


def test_numbered_fastener_size_is_not_mistaken_for_hole_quantity(
    tmp_path, monkeypatch
) -> None:
    four_hole = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-four-number-eight", display_name="Four Number 8"),
        "quantity-four-number-eight",
    )
    eight_hole = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-eight-hole", display_name="Eight Holes"),
        "quantity-eight-hole",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (eight_hole, "Eight mounting holes", "bracket", 100, 0, 0),
            (four_hole, "Four #8 mounting holes", "bracket", 1, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    brief = "four #8 mounting holes for a wall bracket"
    stored = retrieval_module._load_stored_recipes(database)
    scores = retrieval_module._semantic_scores(
        retrieval_module._token_weights(brief, expand=True), stored
    )
    score_by_id = {
        candidate.record.recipe_id: score
        for candidate, score in zip(stored, scores, strict=True)
    }

    assert score_by_id["rcp-eight-hole"] == 0.0
    assert [
        record.recipe_id
        for record in retrieval_module.retrieve_candidates(brief, [], limit=2)
    ] == ["rcp-four-number-eight", "rcp-eight-hole"]


def test_retrieve_candidates_reads_normalized_track_six_tables(
    tmp_path, monkeypatch
) -> None:
    bracket = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-normalized-bracket", display_name="Normalized Bracket"),
        "normalized-bracket",
    )
    database = tmp_path / "recipes.db"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE recipe_records (
                recipe_id TEXT PRIMARY KEY,
                record_json TEXT NOT NULL,
                source_sha256 TEXT NOT NULL,
                display_name TEXT NOT NULL,
                admission_status TEXT NOT NULL
            );
            CREATE TABLE recipe_stats (
                recipe_id TEXT PRIMARY KEY,
                pass_count INTEGER NOT NULL,
                attempt_count INTEGER NOT NULL
            );
            CREATE TABLE recipe_compatibility_tags (
                recipe_id TEXT NOT NULL,
                tag TEXT NOT NULL
            );
            """
        )
        connection.execute(
            "INSERT INTO recipe_records VALUES (?, ?, ?, ?, ?)",
            (
                bracket.recipe_id,
                bracket.model_dump_json(),
                bracket.source.sha256,
                bracket.display_name,
                bracket.admission_status,
            ),
        )
        connection.execute(
            "INSERT INTO recipe_stats VALUES (?, ?, ?)",
            (bracket.recipe_id, 7, 9),
        )
        connection.executemany(
            "INSERT INTO recipe_compatibility_tags VALUES (?, ?)",
            [
                (bracket.recipe_id, "bracket"),
                (bracket.recipe_id, "mounting"),
            ],
        )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    result = retrieval_module.retrieve_candidates(
        "mounting bracket", ["height_mm"], limit=1
    )

    assert [record.recipe_id for record in result] == ["rcp-normalized-bracket"]


def test_conflicting_telemetry_aliases_invalidate_only_that_row(
    tmp_path, monkeypatch
) -> None:
    valid = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-valid-telemetry", display_name="Telemetry Bracket"),
        "valid-telemetry",
    )
    conflicting = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-conflicting-telemetry", display_name="Telemetry Bracket"),
        "conflicting-telemetry",
    )
    database = tmp_path / "recipes.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE recipes (
                recipe_json TEXT NOT NULL,
                intent_description TEXT,
                tags TEXT,
                pass_count INTEGER,
                verified_pass_count INTEGER,
                fail_count INTEGER,
                verified_fail_count INTEGER,
                is_default INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        connection.executemany(
            "INSERT INTO recipes VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    valid.model_dump_json(),
                    "Telemetry bracket",
                    "bracket",
                    5,
                    5,
                    0,
                    0,
                    0,
                ),
                (
                    conflicting.model_dump_json(),
                    "Telemetry bracket",
                    "bracket",
                    5,
                    4,
                    0,
                    0,
                    0,
                ),
            ],
        )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    result = retrieval_module.retrieve_candidates("telemetry bracket", [], limit=2)

    assert [record.recipe_id for record in result] == ["rcp-valid-telemetry"]


def test_public_exports_preserve_legacy_and_brief_retrieval_apis() -> None:
    assert {
        "Recipe",
        "RecipeQuery",
        "RecipeRetriever",
        "RetrievalCandidate",
        "RetrievalResult",
        "retrieve_candidates",
    } <= set(retrieval_module.__all__)


def test_meaningful_term_cap_skips_noise_before_counting() -> None:
    after_noise = retrieval_module._token_weights(
        ("the_and_of " * 300) + "four-hole bracket", expand=True
    )
    assert {"4_hole", "bracket"} <= set(after_noise)

    oversized_compound = "_".join(f"term{index}" for index in range(300))
    bounded = retrieval_module._token_weights(oversized_compound)
    assert len(bounded) == retrieval_module.MAX_QUERY_TERMS

    derived = retrieval_module._token_weights(
        " ".join(f"feature{index}s" for index in range(256)), expand=True
    )
    assert len(derived) == retrieval_module.MAX_QUERY_TERMS
    assert "feature0" in derived
    assert "feature0s" not in derived


def test_bounded_tags_deduplicate_before_whole_tag_budgeting() -> None:
    long_tag = "x" * (retrieval_module.MAX_TAG_CHARS - 1)
    assert retrieval_module._bounded_tags([long_tag, long_tag]) == (long_tag,)
    assert retrieval_module._bounded_tags(
        ["brácket", "bra\u0301cket"]
    ) == ("brácket",)
    assert retrieval_module._bounded_tags(["😀", "🚀", "⚙️", "bracket"]) == (
        "bracket",
    )
    assert retrieval_module._bounded_tags(
        (["the"] * retrieval_module.MAX_TAG_ITEMS) + ["bracket"]
    ) == ("bracket",)
    assert retrieval_module._bounded_tags(["bracket", "bracket!"]) == (
        "bracket",
    )


def test_partial_normalized_schema_never_falls_back_to_compact_rows(
    tmp_path, monkeypatch
) -> None:
    compact = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-stale-compact", display_name="Stale Compact Bracket"),
        "stale-compact",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [(compact, "Stale compact bracket", "bracket", 50, 0, 0)],
    )
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE recipe_records (recipe_id TEXT, record_json TEXT)"
        )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    assert retrieval_module.retrieve_candidates("bracket", []) == []


def test_normalized_rows_require_id_source_and_valid_attempt_binding(
    tmp_path, monkeypatch
) -> None:
    valid = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-bound-valid", display_name="Bound Bracket"),
        "bound-valid",
    )
    injected = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-json-injected", display_name="Injected Bracket"),
        "json-injected",
    )
    stale = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-stale-source", display_name="Stale Bracket"),
        "stale-source",
    )
    invalid_stats = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-invalid-stats", display_name="Invalid Stats Bracket"),
        "invalid-stats",
    )
    database = tmp_path / "recipes.db"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE recipe_records (
                recipe_id TEXT,
                record_json TEXT,
                source_sha256 TEXT,
                display_name TEXT,
                admission_status TEXT
            );
            CREATE TABLE recipe_stats (
                recipe_id TEXT,
                pass_count INTEGER,
                attempt_count INTEGER
            );
            CREATE TABLE recipe_compatibility_tags (
                recipe_id TEXT,
                tag TEXT
            );
            """
        )
        record_rows = [
            (
                valid.recipe_id,
                valid.model_dump_json(),
                valid.source.sha256,
                valid.display_name,
                valid.admission_status,
            ),
            (
                "rcp-relational-other",
                injected.model_dump_json(),
                injected.source.sha256,
                injected.display_name,
                injected.admission_status,
            ),
            (
                stale.recipe_id,
                stale.model_dump_json(),
                "0" * 64,
                stale.display_name,
                stale.admission_status,
            ),
            (
                invalid_stats.recipe_id,
                invalid_stats.model_dump_json(),
                invalid_stats.source.sha256,
                invalid_stats.display_name,
                invalid_stats.admission_status,
            ),
        ]
        connection.executemany(
            "INSERT INTO recipe_records VALUES (?, ?, ?, ?, ?)", record_rows
        )
        connection.executemany(
            "INSERT INTO recipe_stats VALUES (?, ?, ?)",
            [
                (valid.recipe_id, 5, 6),
                ("rcp-relational-other", 5, 5),
                (stale.recipe_id, 100, 100),
                (invalid_stats.recipe_id, 3, 2),
            ],
        )
        connection.executemany(
            "INSERT INTO recipe_compatibility_tags VALUES (?, ?)",
            [(recipe_id, "bracket") for recipe_id, *_ in record_rows],
        )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    result = retrieval_module.retrieve_candidates("bracket", [], limit=5)

    assert [record.recipe_id for record in result] == ["rcp-bound-valid"]


def test_conflicting_compact_duplicate_rows_fail_closed(
    tmp_path, monkeypatch
) -> None:
    recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-duplicate-row", display_name="Duplicate Bracket"),
        "duplicate-row",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database,
        [
            (recipe, "Duplicate bracket", "bracket", 5, 0, 0),
            (recipe, "Duplicate bracket", "bracket", 6, 0, 0),
        ],
    )
    monkeypatch.setattr(retrieval_module, "DB_PATH", database)

    assert retrieval_module.retrieve_candidates("bracket", []) == []


def test_compact_rows_bind_physical_id_and_reject_multiple_payload_aliases(
    tmp_path, monkeypatch
) -> None:
    recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-compact-bound", display_name="Compact Bound Bracket"),
        "compact-bound",
    )
    mismatched_database = tmp_path / "mismatched.db"
    with sqlite3.connect(mismatched_database) as connection:
        connection.execute(
            """
            CREATE TABLE recipes (
                recipe_id TEXT,
                recipe_json TEXT,
                intent_description TEXT,
                tags TEXT,
                pass_count INTEGER,
                fail_count INTEGER,
                is_default INTEGER
            )
            """
        )
        connection.execute(
            "INSERT INTO recipes VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "rcp-compact-other",
                recipe.model_dump_json(),
                "Compact bound bracket",
                "bracket",
                5,
                0,
                0,
            ),
        )
    monkeypatch.setattr(retrieval_module, "DB_PATH", mismatched_database)
    assert retrieval_module.retrieve_candidates("bracket", []) == []

    ambiguous_database = tmp_path / "ambiguous.db"
    with sqlite3.connect(ambiguous_database) as connection:
        connection.execute(
            "CREATE TABLE recipes (recipe_json TEXT, record_json TEXT)"
        )
        connection.execute(
            "INSERT INTO recipes VALUES (?, ?)",
            (recipe.model_dump_json(), recipe.model_dump_json()),
        )
    monkeypatch.setattr(retrieval_module, "DB_PATH", ambiguous_database)
    assert retrieval_module.retrieve_candidates("bracket", []) == []


def test_duplicate_required_parameter_names_are_rejected(monkeypatch) -> None:
    monkeypatch.setattr(
        retrieval_module,
        "_load_stored_recipes",
        lambda path: pytest.fail("invalid input must fail before database access"),
    )
    with pytest.raises(ValueError, match="duplicate required parameter"):
        retrieval_module.retrieve_candidates(
            "bracket", ["height_mm", "height_mm"]
        )


@pytest.mark.parametrize("invalid", [(), "height_mm", None, {}])
def test_required_parameter_container_must_be_a_list(invalid, monkeypatch) -> None:
    monkeypatch.setattr(
        retrieval_module,
        "_load_stored_recipes",
        lambda path: pytest.fail("invalid input must fail before database access"),
    )
    with pytest.raises(TypeError):
        retrieval_module.retrieve_candidates("bracket", invalid)


@pytest.mark.parametrize(
    "invalid",
    ["", "Height_mm", "height mm", "1height", "height__mm", "x" * 65],
)
def test_required_parameter_names_use_canonical_schema_tokens(
    invalid, monkeypatch
) -> None:
    monkeypatch.setattr(
        retrieval_module,
        "_load_stored_recipes",
        lambda path: pytest.fail("invalid input must fail before database access"),
    )
    with pytest.raises(ValueError):
        retrieval_module.retrieve_candidates("bracket", [invalid])


@pytest.mark.parametrize("invalid", [True, False, 1.0, "5", None, 0, 101])
def test_retrieval_limit_is_strict_and_bounded(invalid, monkeypatch) -> None:
    monkeypatch.setattr(
        retrieval_module,
        "_load_stored_recipes",
        lambda path: pytest.fail("invalid input must fail before database access"),
    )
    with pytest.raises(ValueError):
        retrieval_module.retrieve_candidates("bracket", [], limit=invalid)


def test_brief_length_is_bounded_before_cache_keying() -> None:
    retained = "bracket "
    prefix = retained + ("x" * (retrieval_module.MAX_BRIEF_CHARS - len(retained)))
    first = retrieval_module._token_weights(prefix + " hole", expand=True)
    second = retrieval_module._token_weights(prefix + " enclosure", expand=True)
    assert first == second
    assert "bracket" in first
    assert "hole" not in first
    assert "enclosure" not in second


@pytest.mark.parametrize("invalid", [None, 1, True, b"height_mm"])
def test_required_parameter_items_must_be_strings(invalid, monkeypatch) -> None:
    monkeypatch.setattr(
        retrieval_module,
        "_load_stored_recipes",
        lambda path: pytest.fail("invalid input must fail before database access"),
    )
    with pytest.raises(TypeError):
        retrieval_module.retrieve_candidates("bracket", [invalid])


def test_required_parameter_count_is_bounded(monkeypatch) -> None:
    monkeypatch.setattr(retrieval_module, "_load_stored_recipes", lambda path: [])
    assert retrieval_module.retrieve_candidates(
        "bracket", [f"parameter_{index}" for index in range(32)]
    ) == []
    with pytest.raises(ValueError, match="more than 32"):
        retrieval_module.retrieve_candidates(
            "bracket", [f"parameter_{index}" for index in range(33)]
        )


@pytest.mark.parametrize("invalid", [None, 1, True, b"bracket"])
def test_brief_must_be_a_string(invalid, monkeypatch) -> None:
    monkeypatch.setattr(
        retrieval_module,
        "_load_stored_recipes",
        lambda path: pytest.fail("invalid input must fail before database access"),
    )
    with pytest.raises(TypeError):
        retrieval_module.retrieve_candidates(invalid, [])


def test_catalog_cache_reuses_database_and_isolates_callers(
    tmp_path, monkeypatch
) -> None:
    recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-cache-hit", display_name="Cached Bracket"),
        "cache-hit",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database, [(recipe, "Cached bracket", "bracket", 5, 0, 0)]
    )
    retrieval_module._cached_stored_recipes.cache_clear()
    real_pool = retrieval_module.SQLiteConnectionPool
    opens = 0

    def counting_pool(*args, **kwargs):
        nonlocal opens
        opens += 1
        return real_pool(*args, **kwargs)

    monkeypatch.setattr(retrieval_module, "SQLiteConnectionPool", counting_pool)
    first = retrieval_module._load_stored_recipes(database)
    second = retrieval_module._load_stored_recipes(database)

    assert opens == 1
    assert first is not second
    assert first == second
    first[0].record.__dict__["display_name"] = "Poisoned Stored Record"
    assert second[0].record.display_name == "Cached Bracket"
    first.clear()
    assert [item.record.recipe_id for item in second] == ["rcp-cache-hit"]
    with pytest.raises(TypeError):
        operator.setitem(second[0].document, "poison", 1)

    monkeypatch.setattr(retrieval_module, "DB_PATH", database)
    public_first = retrieval_module.retrieve_candidates("bracket", [])
    public_first[0].__dict__["display_name"] = "Poisoned"
    public_second = retrieval_module.retrieve_candidates("bracket", [])
    assert public_second[0].display_name == "Cached Bracket"
    assert public_first[0] is not public_second[0]


def test_catalog_cache_does_not_remember_transient_open_failure(
    tmp_path, monkeypatch
) -> None:
    recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-cache-retry", display_name="Retry Bracket"),
        "cache-retry",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database, [(recipe, "Retry bracket", "bracket", 5, 0, 0)]
    )
    retrieval_module._cached_stored_recipes.cache_clear()
    real_pool = retrieval_module.SQLiteConnectionPool
    attempts = 0

    def flaky_pool(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise retrieval_module.RecipeDatabaseError("temporarily unavailable")
        return real_pool(*args, **kwargs)

    monkeypatch.setattr(retrieval_module, "SQLiteConnectionPool", flaky_pool)
    recovered = retrieval_module._load_stored_recipes(database)
    cached = retrieval_module._load_stored_recipes(database)

    assert attempts == 2
    assert [item.record.recipe_id for item in recovered] == ["rcp-cache-retry"]
    assert [item.record.recipe_id for item in cached] == ["rcp-cache-retry"]


def test_catalog_cache_caps_persistent_open_failures(tmp_path, monkeypatch) -> None:
    recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-cache-unavailable"),
        "cache-unavailable",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database, [(recipe, "Unavailable bracket", "bracket", 5, 0, 0)]
    )
    retrieval_module._cached_stored_recipes.cache_clear()
    attempts = 0

    def unavailable_pool(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        raise retrieval_module.RecipeDatabaseError("still unavailable")

    monkeypatch.setattr(retrieval_module, "SQLiteConnectionPool", unavailable_pool)
    assert retrieval_module._load_stored_recipes(database) == []
    assert attempts == 2


def test_catalog_cache_keeps_race_and_failure_retry_budgets_separate(
    tmp_path, monkeypatch
) -> None:
    recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-cache-race-retry"),
        "cache-race-retry",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database, [(recipe, "Race retry bracket", "bracket", 5, 0, 0)]
    )
    retrieval_module._cached_stored_recipes.cache_clear()
    initial = retrieval_module._catalog_fingerprint(database)
    assert initial is not None
    resolved, database_fingerprint, wal_fingerprint = initial
    changed_database_fingerprint = (
        *database_fingerprint[:3],
        database_fingerprint[3] + 1,
        *database_fingerprint[4:],
    )
    changed = (resolved, changed_database_fingerprint, wal_fingerprint)
    fingerprints = iter(
        (initial, initial, changed, changed, changed, changed, changed)
    )
    monkeypatch.setattr(
        retrieval_module,
        "_catalog_fingerprint",
        lambda _path: next(fingerprints),
    )
    real_pool = retrieval_module.SQLiteConnectionPool
    attempts = 0

    def racing_pool(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise retrieval_module.RecipeDatabaseError("one-off race failure")
        return real_pool(*args, **kwargs)

    monkeypatch.setattr(retrieval_module, "SQLiteConnectionPool", racing_pool)
    recovered = retrieval_module._load_stored_recipes(database)

    assert attempts == 3
    assert [item.record.recipe_id for item in recovered] == [
        "rcp-cache-race-retry"
    ]


def test_catalog_cache_invalidates_after_database_update(tmp_path) -> None:
    first_recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-cache-first", display_name="First Bracket"),
        "cache-first",
    )
    second_recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-cache-second", display_name="Second Bracket"),
        "cache-second",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database, [(first_recipe, "First bracket", "bracket", 5, 0, 0)]
    )
    retrieval_module._cached_stored_recipes.cache_clear()
    initial = retrieval_module._load_stored_recipes(database)
    assert [item.record.recipe_id for item in initial] == ["rcp-cache-first"]

    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO recipes VALUES (?, ?, ?, ?, ?, ?)",
            (
                second_recipe.model_dump_json(),
                "Second bracket",
                "bracket",
                5,
                0,
                0,
            ),
        )

    refreshed = retrieval_module._load_stored_recipes(database)
    assert [item.record.recipe_id for item in refreshed] == [
        "rcp-cache-first",
        "rcp-cache-second",
    ]


def test_catalog_cache_detects_same_size_update_with_restored_mtime(
    tmp_path,
) -> None:
    recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-cache-content-anchor"),
        "cache-content-anchor",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database, [(recipe, "Alpha bracket", "bracket", 5, 0, 0)]
    )
    retrieval_module._cached_stored_recipes.cache_clear()
    before = database.stat()
    initial = retrieval_module._load_stored_recipes(database)
    assert "alpha" in initial[0].document

    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE recipes SET intent_description = ?",
            ("Omega bracket",),
        )
    os.utime(database, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = database.stat()
    assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )

    refreshed = retrieval_module._load_stored_recipes(database)
    assert "omega" in refreshed[0].document
    assert "alpha" not in refreshed[0].document


def test_catalog_cache_missing_and_replacement_do_not_return_stale_rows(
    tmp_path,
) -> None:
    first_recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-before-replace", display_name="Before Replace"),
        "before-replace",
    )
    replacement_recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-after-replace", display_name="After Replace"),
        "after-replace",
    )
    database = tmp_path / "recipes.db"
    replacement = tmp_path / "replacement.db"
    _write_candidate_database(
        database, [(first_recipe, "Before replace", "bracket", 5, 0, 0)]
    )
    _write_candidate_database(
        replacement,
        [(replacement_recipe, "After replace", "bracket", 5, 0, 0)],
    )
    retrieval_module._cached_stored_recipes.cache_clear()
    assert retrieval_module._load_stored_recipes(database)

    database.unlink()
    assert retrieval_module._load_stored_recipes(database) == []
    replacement.replace(database)

    replaced = retrieval_module._load_stored_recipes(database)
    assert [item.record.recipe_id for item in replaced] == ["rcp-after-replace"]


def test_catalog_cache_invalidates_on_uncheckpointed_wal_change(tmp_path) -> None:
    first_recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-wal-first", display_name="WAL First"),
        "wal-first",
    )
    second_recipe = _admitted_for_database(
        tmp_path,
        approved_recipe("rcp-wal-second", display_name="WAL Second"),
        "wal-second",
    )
    database = tmp_path / "recipes.db"
    _write_candidate_database(
        database, [(first_recipe, "WAL first", "bracket", 5, 0, 0)]
    )
    retrieval_module._cached_stored_recipes.cache_clear()

    with sqlite3.connect(database) as writer:
        writer.execute("PRAGMA journal_mode = WAL")
        assert retrieval_module._load_stored_recipes(database)
        database_before = retrieval_module._stat_fingerprint(database)
        writer.execute(
            "INSERT INTO recipes VALUES (?, ?, ?, ?, ?, ?)",
            (
                second_recipe.model_dump_json(),
                "WAL second",
                "bracket",
                5,
                0,
                0,
            ),
        )
        writer.commit()
        assert retrieval_module._stat_fingerprint(database) == database_before
        assert database.with_name(f"{database.name}-wal").exists()
        refreshed = retrieval_module._load_stored_recipes(database)

    assert [item.record.recipe_id for item in refreshed] == [
        "rcp-wal-first",
        "rcp-wal-second",
    ]
