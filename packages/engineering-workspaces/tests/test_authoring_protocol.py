from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

import engineering_workspaces.authoring_protocol as protocol_module
from engineering_workspaces.authoring_protocol import (
    ABSENT_CONTENT_HASH,
    AUTHORING_MODEL,
    AUTHORING_PROVIDER,
    AuthoringProtocolError,
    PatchBundle,
    PromptKind,
    PromptRegistry,
    content_hash,
    file_map_hash,
)


def _operation(
    *,
    op: str,
    path: str,
    expected: str,
    content: str | None,
) -> dict[str, object]:
    return {
        "op": op,
        "path": path,
        "expected_base_hash": expected,
        "content_hash": (
            ABSENT_CONTENT_HASH if content is None else content_hash(content.encode("utf-8"))
        ),
        "content": content,
    }


def _bundle_mapping(
    files: dict[str, bytes | str],
    operations: list[dict[str, object]],
    *,
    scopes: list[str] | None = None,
) -> dict[str, object]:
    return {
        "protocol_version": "1.0.0",
        "base_revision_hash": file_map_hash(files),
        "intent": "patch",
        "allowed_edit_scope": scopes or ["source/parts/**"],
        "operations": operations,
        "preserve_requirements": ["REQ-envelope"],
        "target_diagnostics": ["DIAG-dimension"],
        "declared_tests": ["TEST-dimension-regression"],
        "expected_artifacts": ["ARTIFACT-part-solid"],
    }


def test_default_prompt_registry_has_exactly_seven_hash_bound_cerebras_routes() -> None:
    registry = PromptRegistry.load_default()

    assert tuple(entry.kind for entry in registry.entries) == tuple(PromptKind)
    assert len(registry.entries) == 7
    assert registry.reference.startswith("sha256:")
    assert len(registry.reference) == 71
    # Pin the whole registry rather than pinning every prompt at one version.
    # Asserting semantic_version == "1.0.0" per entry made prompt text
    # unversionable -- correcting a contract defect had to either lie about the
    # version or fail here.  This reference covers every prompt byte and every
    # manifest field, so unintended drift still fails loudly, and a deliberate
    # prompt change shows up as exactly one reviewable line.
    # Changed 2026-08-02: initial_implementation 1.4.0 -> 1.5.0, adding
    # `host_design_context` as mandatory host-owned input. The author was being
    # measured against allocated features it was never shown -- `host_input` carried
    # only `host_generation_prompt` and `overall_envelope_constraint`, and
    # `preserve_requirements` carries IDs rather than content.
    assert registry.reference == (
        "sha256:98a22850b97d867922c617b886a4fb4d7473ced13c4bc5ab8d9e0ea0f81b9f15"
    )
    for entry in registry.entries:
        assert re.fullmatch(r"\d+\.\d+\.\d+", entry.semantic_version)
        assert entry.input_schema_version == "1.0.0"
        assert entry.output_schema_version == "1.0.0"
        assert entry.compatible_workspace_versions == ("1.0.0",)
        assert entry.compatible_tool_plugin_sdk_versions == ("1.0.0",)
        assert entry.provider == AUTHORING_PROVIDER
        assert entry.model == AUTHORING_MODEL
        assert entry.change_notes
        assert entry.fixture_ids
        assert content_hash(registry.prompt_for(entry.kind).encode()) == entry.content_hash
        assert registry.entry_for(entry.kind.value) is entry


def test_prompt_registry_cannot_be_mutated_after_hash_verification() -> None:
    registry = PromptRegistry.load_default()

    with pytest.raises(AttributeError, match="immutable"):
        registry.reference = content_hash(b"replacement")


def test_prompt_registry_rejects_mutated_prompt_under_immutable_version(
    tmp_path: Path,
) -> None:
    source = Path(protocol_module.__file__).with_name("prompts")
    copied = tmp_path / "prompts"
    shutil.copytree(source, copied)
    target = copied / "dimensional-v1.txt"
    target.write_text(target.read_text() + "silent behavioral mutation\n")

    with pytest.raises(AuthoringProtocolError, match="asset hash mismatch"):
        PromptRegistry.load_default(copied)


def test_prompt_registry_materializes_idempotently_and_refuses_version_collision(
    tmp_path: Path,
) -> None:
    registry = PromptRegistry.load_default()
    target = tmp_path / "workspace" / "prompts"

    first = registry.materialize(target)
    second = registry.materialize(target)

    assert first["manifest"] == second["manifest"]
    assert json.loads(first["manifest"].read_text())["registry_sha256"] == registry.reference
    for entry in registry.entries:
        assert first[entry.kind.value].read_text() == registry.prompt_for(entry.kind)

    first[PromptKind.VISUAL.value].write_text("changed without a new semantic version\n")
    with pytest.raises(AuthoringProtocolError, match="conflicting content"):
        registry.materialize(target)


def test_patch_bundle_applies_minimal_file_map_patch_without_mutating_input() -> None:
    original = {
        "source/parts/shaft.py": b"LENGTH_MM = 10\n",
        "source/parts/unrelated.py": b"WIDTH_MM = 4\n",
    }
    updated = "LENGTH_MM = 12\n"
    mapping = _bundle_mapping(
        original,
        [
            _operation(
                op="patch",
                path="source/parts/shaft.py",
                expected=content_hash(original["source/parts/shaft.py"]),
                content=updated,
            )
        ],
    )

    bundle = PatchBundle.from_json("\n  " + json.dumps(mapping) + "\n")
    result = bundle.apply(original, allowed_paths={"source/parts/shaft.py"})

    assert result == {
        "source/parts/shaft.py": updated.encode(),
        "source/parts/unrelated.py": b"WIDTH_MM = 4\n",
    }
    assert original["source/parts/shaft.py"] == b"LENGTH_MM = 10\n"
    assert bundle.to_mapping() == mapping


def test_patch_bundle_supports_create_replace_patch_and_delete_transactions() -> None:
    original = {
        "source/parts/replace.py": "old replace\n",
        "source/parts/patch.py": "old patch\n",
        "source/parts/delete.py": "delete me\n",
    }
    mapping = _bundle_mapping(
        original,
        [
            _operation(
                op="create",
                path="source/parts/create.py",
                expected=ABSENT_CONTENT_HASH,
                content="created\n",
            ),
            _operation(
                op="replace",
                path="source/parts/replace.py",
                expected=content_hash(original["source/parts/replace.py"].encode()),
                content="replaced\n",
            ),
            _operation(
                op="patch",
                path="source/parts/patch.py",
                expected=content_hash(original["source/parts/patch.py"].encode()),
                content="patched\n",
            ),
            _operation(
                op="delete",
                path="source/parts/delete.py",
                expected=content_hash(original["source/parts/delete.py"].encode()),
                content=None,
            ),
        ],
    )

    result = PatchBundle.from_mapping(mapping).apply(original, allowed_paths=["source/**"])

    assert result == {
        "source/parts/create.py": b"created\n",
        "source/parts/replace.py": b"replaced\n",
        "source/parts/patch.py": b"patched\n",
    }


def test_model_patch_proposal_binds_host_computed_result_hash() -> None:
    original: dict[str, str] = {}
    operation = _operation(
        op="create",
        path="source/parts/generated.py",
        expected=ABSENT_CONTENT_HASH,
        content="VALUE = 42\n",
    )
    operation["content_hash"] = "host-compute"
    mapping = _bundle_mapping(original, [operation])
    mapping["intent"] = "create"

    bundle = PatchBundle.from_model_json(json.dumps(mapping))
    fenced_bundle = PatchBundle.from_model_json(
        "```JSON\n" + json.dumps(mapping) + "\n```"
    )

    assert bundle.operations[0].content_hash == content_hash(b"VALUE = 42\n")
    assert fenced_bundle == bundle
    assert bundle.apply(
        original,
        allowed_paths=["source/parts/generated.py"],
    ) == {"source/parts/generated.py": b"VALUE = 42\n"}
    with pytest.raises(AuthoringProtocolError, match="followed by prose"):
        PatchBundle.from_model_json(json.dumps(mapping) + "\nDone.")


@pytest.mark.parametrize(
    ("model_output", "diagnostic"),
    [
        (
            "```python\n{}\n```",
            "Markdown fence must contain one JSON payload and no prose",
        ),
        (
            "```json\n{}\n```\nDone.",
            "Markdown fence must contain one JSON payload and no prose",
        ),
        ("Here is the requested JSON:\n{}", "starts with a non-JSON prefix"),
        ("Here is the requested JSON:\n```json\n{}\n```", "non-JSON prefix"),
        ('{"operations": [}', "malformed JSON at line 1 column 17"),
    ],
)
def test_model_json_diagnostics_distinguish_framing_from_syntax(
    model_output: str,
    diagnostic: str,
) -> None:
    with pytest.raises(AuthoringProtocolError, match=diagnostic):
        PatchBundle.from_model_json(model_output)


def test_patch_bundle_rejects_stale_revision_and_stale_file_hashes() -> None:
    original = {"source/parts/a.py": "A = 1\n"}
    operation = _operation(
        op="patch",
        path="source/parts/a.py",
        expected=content_hash(original["source/parts/a.py"].encode()),
        content="A = 2\n",
    )
    mapping = _bundle_mapping(original, [operation])
    stale_revision = dict(mapping)
    stale_revision["base_revision_hash"] = content_hash(b"another revision")
    with pytest.raises(AuthoringProtocolError, match="revision hash is stale"):
        PatchBundle.from_mapping(stale_revision).apply(
            original,
            allowed_paths=["source/parts/a.py"],
        )

    stale_operation = dict(operation)
    stale_operation["expected_base_hash"] = content_hash(b"stale file")
    bundle = PatchBundle.from_mapping(_bundle_mapping(original, [stale_operation]))
    with pytest.raises(AuthoringProtocolError, match="base hash is stale"):
        bundle.apply(original, allowed_paths=["source/parts/a.py"])


@pytest.mark.parametrize(
    "attack_path",
    [
        "../source/parts/a.py",
        "source/../secrets.txt",
        "source/./parts/a.py",
        "/source/parts/a.py",
        "source\\parts\\a.py",
        "source//parts/a.py",
        "source/.git/config",
        "source/parts/con.py",
        "source/parts/trailing.",
        "artifacts/result.json",
    ],
)
def test_patch_bundle_rejects_path_attacks(attack_path: str) -> None:
    original = {"source/parts/a.py": "A = 1\n"}
    mapping = _bundle_mapping(
        original,
        [
            _operation(
                op="patch",
                path=attack_path,
                expected=content_hash(original["source/parts/a.py"].encode()),
                content="A = 2\n",
            )
        ],
    )
    with pytest.raises(AuthoringProtocolError, match="path|source"):
        PatchBundle.from_mapping(mapping)


def test_patch_bundle_rejects_duplicate_paths_and_declared_scope_escape() -> None:
    original = {"source/parts/a.py": "A = 1\n"}
    operation = _operation(
        op="patch",
        path="source/parts/a.py",
        expected=content_hash(original["source/parts/a.py"].encode()),
        content="A = 2\n",
    )
    with pytest.raises(AuthoringProtocolError, match="duplicate operation path"):
        PatchBundle.from_mapping(_bundle_mapping(original, [operation, operation]))

    outside = dict(operation)
    outside["path"] = "source/assemblies/a.py"
    with pytest.raises(AuthoringProtocolError, match="outside allowed_edit_scope"):
        PatchBundle.from_mapping(_bundle_mapping(original, [outside]))

    create_upper = _operation(
        op="create",
        path="source/parts/New.py",
        expected=ABSENT_CONTENT_HASH,
        content="A = 1\n",
    )
    create_lower = dict(create_upper)
    create_lower["path"] = "source/parts/new.py"
    with pytest.raises(AuthoringProtocolError, match="case-colliding"):
        PatchBundle.from_mapping(
            _bundle_mapping(original, [create_upper, create_lower])
        )


def test_patch_bundle_rejects_caller_scope_escape_and_extra_prose() -> None:
    original = {"source/parts/a.py": "A = 1\n"}
    mapping = _bundle_mapping(
        original,
        [
            _operation(
                op="patch",
                path="source/parts/a.py",
                expected=content_hash(original["source/parts/a.py"].encode()),
                content="A = 2\n",
            )
        ],
    )
    bundle = PatchBundle.from_mapping(mapping)
    with pytest.raises(AuthoringProtocolError, match="caller allowed_paths"):
        bundle.apply(original, allowed_paths=["source/parts/b.py"])
    with pytest.raises(AuthoringProtocolError, match="followed by prose"):
        PatchBundle.from_json(json.dumps(mapping) + "\nI fixed the design.")


def test_patch_bundle_rejects_duplicate_json_keys_and_result_hash_forgery() -> None:
    with pytest.raises(AuthoringProtocolError, match="duplicate JSON key"):
        PatchBundle.from_json('{"protocol_version":"1.0.0","protocol_version":"1.0.0"}')

    original = {"source/parts/a.py": "A = 1\n"}
    operation = _operation(
        op="patch",
        path="source/parts/a.py",
        expected=content_hash(original["source/parts/a.py"].encode()),
        content="A = 2\n",
    )
    operation["content_hash"] = content_hash(b"forged result")
    with pytest.raises(AuthoringProtocolError, match="content hash mismatch"):
        PatchBundle.from_mapping(_bundle_mapping(original, [operation]))
