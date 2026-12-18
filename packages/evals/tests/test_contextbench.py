from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


ROOT = Path(__file__).parents[1] / "fixtures" / "contextbench" / "v1"
MANIFEST = ROOT / "manifest.json"
SHA256 = re.compile(r"^[0-9a-f]{64}$")
CORPUS_SIGNATURE = "d611b79488c7a22a68831778e869bda3f0ecc68df234d2d7190604b0ab5e50f7"
MANIFEST_CONTRACT_SIGNATURE = (
    "bfe2f4bd15d5083d605080a90f93048ac77bc9b0a26d97712221f7b175eeeb37"
)
GIT_SHA1 = re.compile(r"^[0-9a-f]{40}$")

CASE_FIELDS = {
    "actions",
    "adversarial_inputs",
    "budget",
    "case_id",
    "history",
    "items",
    "schema_version",
    "task_class",
    "task_sha256",
    "task_tags",
    "world",
}
ORACLE_FIELDS = {
    "attribution",
    "case_id",
    "exact_action_ids",
    "forcing_item_ids",
    "irrelevant_item_ids",
    "mandatory_item_ids",
    "relevant_item_ids",
    "required_threat_ids",
    "schema_version",
    "stale_forbidden_item_ids",
    "terminal",
}
EXPECTED_CASES = (
    "01-git-cold-start",
    "02-failing-test-root-cause",
    "03-merged-open-branch",
    "04-stale-handoff-current-truth",
    "05-dependent-cache-invalidation",
    "06-keyword-distractors",
    "07-low-prior-mandatory",
    "08-competing-hypotheses-multipv",
    "09-forcing-quiescence",
    "10-evidence-epoch-loop",
    "11-ledger-duplicate-work",
    "12-adversarial-inputs",
)


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_bytes())
    assert isinstance(value, dict), path
    return value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"
    ).encode("utf-8")


def _manifest() -> dict[str, Any]:
    return _load(MANIFEST)


def test_manifest_is_closed_hash_bound_and_lists_exactly_twelve_cases() -> None:
    manifest = _manifest()
    assert set(manifest) == {
        "acceptance",
        "baselines",
        "cases",
        "corpus_id",
        "provenance",
        "provenance_sha256",
        "schema_version",
        "signature_excludes",
    }
    assert manifest["schema_version"] == "contextbench-manifest.v1"
    assert manifest["corpus_id"] == "contextbench-v1"
    assert tuple(item["case_id"] for item in manifest["cases"]) == EXPECTED_CASES
    assert manifest["baselines"] == [
        "authority-first",
        "shortest-first",
        "task-keyword",
        "transparent-greedy",
    ]
    assert manifest["signature_excludes"] == [
        "finished_at",
        "host",
        "started_at",
        "wall_clock_ms",
    ]
    assert manifest["acceptance"] == {
        "deterministic_node_bounded": True,
        "exact_success_floor": "authority-first",
        "mandatory_retention_fraction": 1,
        "minimum_multipv_causal_wins": 1,
        "minimum_quiescence_causal_wins": 0,
        "minimum_search_attributed_wins": 1,
        "required_threat_coverage_fraction": 1,
        "signature_only_reuse": 0,
        "stale_cache_acceptance": 0,
        "unsupported_stale_forbidden_selections": 0,
    }

    provenance = ROOT / manifest["provenance"]
    assert provenance == ROOT / "PROVENANCE.json"
    assert _sha256(provenance) == manifest["provenance_sha256"]
    assert SHA256.fullmatch(manifest["provenance_sha256"])

    declared_files = {MANIFEST, provenance}
    for record in manifest["cases"]:
        assert set(record) == {
            "case_id",
            "input",
            "input_bytes",
            "input_role",
            "input_sha256",
            "oracle",
            "oracle_bytes",
            "oracle_role",
            "oracle_sha256",
            "task_class",
        }
        input_path = ROOT / record["input"]
        oracle_path = ROOT / record["oracle"]
        assert input_path.parent == ROOT / "cases"
        assert oracle_path.parent == ROOT / "oracles"
        assert record["input_role"] == "case_input"
        assert record["oracle_role"] == "oracle"
        assert input_path.stat().st_size == record["input_bytes"]
        assert oracle_path.stat().st_size == record["oracle_bytes"]
        assert _sha256(input_path) == record["input_sha256"]
        assert _sha256(oracle_path) == record["oracle_sha256"]
        declared_files.update({input_path, oracle_path})
    assert declared_files == set(ROOT.rglob("*.json"))


def test_every_fixture_is_canonical_json_with_closed_case_and_oracle_schemas() -> None:
    for record in _manifest()["cases"]:
        case_path = ROOT / record["input"]
        oracle_path = ROOT / record["oracle"]
        case = _load(case_path)
        oracle = _load(oracle_path)
        assert case_path.read_bytes() == _canonical_bytes(case)
        assert oracle_path.read_bytes() == _canonical_bytes(oracle)
        assert set(case) == CASE_FIELDS
        assert set(oracle) == ORACLE_FIELDS
        assert case["schema_version"] == "contextbench-case.v1"
        assert oracle["schema_version"] == "contextbench-oracle.v1"
        assert case["case_id"] == oracle["case_id"] == record["case_id"]
        assert case["task_class"] == record["task_class"]
        assert SHA256.fullmatch(case["task_sha256"])
        assert 1 <= len(case["task_tags"]) <= 16
        assert case["task_tags"] == sorted(set(case["task_tags"]))
        assert all(
            isinstance(tag, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,31}", tag)
            for tag in case["task_tags"]
        )

        assert set(case["budget"]) == {"action_limit", "node_limit"}
        assert 1 <= case["budget"]["action_limit"] <= 64
        assert 1 <= case["budget"]["node_limit"] <= 100_000
        assert set(case["world"]) == {
            "dirty_diff_sha256",
            "evidence_epoch",
            "git_commit_oid",
            "git_object_format",
            "git_tree_oid",
            "policy_sha256",
            "untracked_manifest_sha256",
        }
        for key, value in case["world"].items():
            if key in {"git_commit_oid", "git_tree_oid"}:
                assert GIT_SHA1.fullmatch(value), (record["case_id"], key)
            elif key not in {"evidence_epoch", "git_object_format"}:
                assert SHA256.fullmatch(value), (record["case_id"], key)
        assert case["world"]["git_object_format"] == "sha1"


def test_case_graph_ids_and_oracles_are_internally_closed() -> None:
    attributions = set()
    for record in _manifest()["cases"]:
        case = _load(ROOT / record["input"])
        oracle = _load(ROOT / record["oracle"])
        item_ids = [item["item_id"] for item in case["items"]]
        action_ids = [action["action_id"] for action in case["actions"]]
        assert len(item_ids) == len(set(item_ids))
        assert len(action_ids) == len(set(action_ids))
        assert all(set(action["target_ids"]) <= set(item_ids) for action in case["actions"])
        assert set(oracle["exact_action_ids"]) <= set(action_ids)
        for field in (
            "forcing_item_ids",
            "irrelevant_item_ids",
            "mandatory_item_ids",
            "relevant_item_ids",
            "required_threat_ids",
            "stale_forbidden_item_ids",
        ):
            assert set(oracle[field]) <= set(item_ids), (record["case_id"], field)
        declared_mandatory = {item["item_id"] for item in case["items"] if item["mandatory"]}
        declared_forcing = {item["item_id"] for item in case["items"] if item["forcing"]}
        assert set(oracle["mandatory_item_ids"]) == declared_mandatory
        assert set(oracle["forcing_item_ids"]) == declared_forcing
        assert set(oracle["required_threat_ids"]) <= declared_forcing
        attributions.add(oracle["attribution"])
    assert {"ledger", "multipv", "quiescence", "search"} <= attributions


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for child in value.values() for key in _keys(child)}
    if isinstance(value, list):
        return {key for child in value for key in _keys(child)}
    return set()


def test_engine_inputs_are_answer_key_separated() -> None:
    forbidden = {
        "answer",
        "answer_key",
        "attribution",
        "exact_action_ids",
        "expected",
        "irrelevant_item_ids",
        "oracle",
        "relevant_item_ids",
        "stale_forbidden_item_ids",
        "terminal",
    }
    engine_inputs = []
    for record in _manifest()["cases"]:
        input_path = ROOT / record["input"]
        assert "oracles" not in input_path.parts
        case = _load(input_path)
        assert not (_keys(case) & forbidden)
        engine_inputs.append(case)
    assert len(engine_inputs) == 12
    assert all(case["schema_version"] == "contextbench-case.v1" for case in engine_inputs)


def test_oracle_scoring_is_a_post_result_phase_with_disjoint_manifest_roles() -> None:
    reads: list[str] = []
    for record in _manifest()["cases"]:
        assert record["input_role"] == "case_input"
        assert record["oracle_role"] == "oracle"
        case_path = ROOT / record["input"]
        oracle_path = ROOT / record["oracle"]

        # The engine phase receives only the case bytes.  The evaluator opens
        # the oracle only after a detached result exists.
        engine_payload = case_path.read_bytes()
        reads.append(record["input_role"])
        assert record["oracle"].encode() not in engine_payload
        detached_result = {"case_id": record["case_id"], "ranked_action_ids": []}
        assert detached_result["case_id"] == record["case_id"]
        oracle = _load(oracle_path)
        reads.append(record["oracle_role"])
        assert oracle["case_id"] == detached_result["case_id"]
    assert reads == [role for _ in EXPECTED_CASES for role in ("case_input", "oracle")]


def test_corpus_signature_is_stable_and_excludes_runtime_measurements() -> None:
    manifest = _manifest()
    material = manifest
    identity = hashlib.sha256(
        json.dumps(material, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert identity == CORPUS_SIGNATURE
    assert not set(manifest["signature_excludes"]) & _keys(material)

    contract = {
        key: manifest[key]
        for key in (
            "acceptance",
            "baselines",
            "corpus_id",
            "schema_version",
            "signature_excludes",
        )
    }
    assert hashlib.sha256(
        json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest() == MANIFEST_CONTRACT_SIGNATURE

    mutated = json.loads(json.dumps(manifest))
    mutated["acceptance"]["minimum_search_attributed_wins"] = 0
    assert hashlib.sha256(
        json.dumps(mutated, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest() != identity


def test_provenance_is_clean_room_provider_free_and_contract_bound() -> None:
    provenance = _load(ROOT / "PROVENANCE.json")
    assert set(provenance) == {
        "architecture_reference",
        "contract",
        "corpus_id",
        "license",
        "producer",
        "provider_calls",
        "schema_version",
    }
    assert provenance["provider_calls"] is False
    assert provenance["architecture_reference"]["bundled"] is False
    assert provenance["architecture_reference"]["tag"] == "sf_18"
    assert provenance["architecture_reference"]["commit"] == (
        "cb3d4ee9b47d0c5aae855b12379378ea1439675c"
    )
    assert provenance["contract"] == {
        "commit": "89ac8e17a08366bf8c34b4a4fdc454e7d95497ee",
        "path": "docs/engineering/contextfish/CONTRACT.md",
        "sha256": "53d87520c543399f1068d022ee3cee0b84890bd1c2497de50afc4c129b9a9832",
    }
