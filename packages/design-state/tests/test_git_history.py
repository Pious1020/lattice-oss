"""Real-Git contract tests for project-local design branches and history."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import pytest
import design_state.history as history_module
from design_state import (
    ApprovalDecision,
    Artifact,
    DesignHistoryError,
    DesignHistoryRepository,
    EngineeringStatus,
    Frame,
    GitCommandError,
    HistoryIntegrityError,
    Interface,
    InvalidHistoryInput,
    MergeConflictError,
    PartSpec,
    Project,
    RefConflictError,
    Requirement,
    StateStore,
    Transform,
    ValidationResult,
)


DIGEST_A = hashlib.sha256(b"geometry-a").hexdigest()
DIGEST_B = hashlib.sha256(b"geometry-b").hexdigest()


def _project(
    *, runs: list[str] | None = None, head_version: str | None = None
) -> Project:
    return Project(
        id="prj-enclosure-history",
        title="Mounting enclosure",
        created_at="2026-07-17T00:00:00Z",
        job_class="electronics_enclosure",
        components=["cmp-shell"],
        runs=runs or [],
        head_version=head_version,
    )


def _spec(**parameters) -> PartSpec:
    defaults = {
        "width_mm": 80.0,
        "depth_mm": 60.0,
        "mount_x_mm": 10.0,
        "mount_y_mm": 10.0,
        "mounting_side": "base",
    }
    defaults.update(parameters)
    return PartSpec(
        id="spec-enclosure-shell",
        component="cmp-shell",
        description="Enclosure shell with a stable mounting feature",
        must_satisfy_interfaces=[],
        template="enclosure_base",
        parameters=defaults,
        geometry_artifact="art-enclosure-step",
    )


def _artifact(digest: str = DIGEST_A) -> Artifact:
    return Artifact(
        id="art-enclosure-step",
        run="run-enclosure",
        kind="step",
        path="artifacts/enclosure.step",
        sha256=digest,
        size_bytes=128,
        producer="att-enclosure",
        source_generation="ver-0000",
    )


def _approval() -> ApprovalDecision:
    return ApprovalDecision(
        id="apv-enclosure-design",
        gate="design_review",
        decision="approved",
        generation="ver-0000",
        state_hash=DIGEST_A,
        affected_entities=["spec-enclosure-shell"],
        affected_artifact_hashes=[DIGEST_A],
        actor_id="reviewer-one",
        rationale="Reviewed only the base enclosure bytes.",
        recorded_at="2026-07-17T00:00:00Z",
    )


def _history(tmp_path: Path) -> DesignHistoryRepository:
    return DesignHistoryRepository.for_project(
        tmp_path / "design-history", "prj-enclosure-history"
    )


def _commit(
    history: DesignHistoryRepository,
    *,
    branch: str,
    expected_tip: str | None,
    entities,
    generation: str,
    message: str,
    metadata: dict | None = None,
):
    return history.commit(
        branch=branch,
        expected_tip=expected_tip,
        entities=entities,
        message=message,
        source_generation=generation,
        source_state_hash=hashlib.sha256(generation.encode()).hexdigest(),
        actor={"kind": "test", "name": "history contract"},
        metadata=metadata,
    )


def _forge_canonical_commit(
    history: DesignHistoryRepository,
    *,
    template_oid: str,
    parents: tuple[str, ...] = (),
    entities=None,
    manifest_updates: dict | None = None,
) -> str:
    template = history.checkout_oid(template_oid)
    manifest = json.loads(json.dumps(template.manifest))
    if entities is None:
        root_entries = {
            name: (mode, kind, oid)
            for mode, kind, oid, name in history._ls_tree_direct(template_oid)
        }
        entities_tree = root_entries["entities"][2]
    else:
        full_records, authored_records = history_module._snapshot_records(entities)
        entity_entries = []
        manifest_records = []
        for entity, payload in full_records:
            blob_oid = history._write_blob(payload)
            filename = f"{entity.id}.json"
            entity_entries.append(("100644", "blob", blob_oid, filename))
            manifest_records.append(
                {
                    "id": entity.id,
                    "type": entity.type,
                    "path": f"entities/{filename}",
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "git_blob_oid": blob_oid,
                    "classification": (
                        "authored" if history_module._is_authored(entity) else "derived"
                    ),
                }
            )
        entities_tree = history._write_tree(entity_entries)
        manifest["entity_records"] = manifest_records
        manifest["full_snapshot_sha256"] = history_module._record_digest(
            [(entity.id, payload) for entity, payload in full_records]
        )
        manifest["authored_state_sha256"] = history_module._record_digest(
            [(entity.id, payload) for entity, payload in authored_records]
        )
        manifest["authored_entity_sha256"] = {
            entity.id: hashlib.sha256(payload).hexdigest() for entity, payload in authored_records
        }
        manifest["artifact_pointers"] = []
        manifest["unsealed_artifact_ids"] = []
        manifest["input_artifact_pointers"] = []
    manifest["parents"] = list(parents)
    manifest.update(manifest_updates or {})
    manifest_blob = history._write_blob(history_module._canonical_json_bytes(manifest))
    root_tree = history._write_tree(
        [
            ("100644", "blob", manifest_blob, "MANIFEST.json"),
            ("040000", "tree", entities_tree, "entities"),
        ]
    )
    arguments = ["commit-tree", root_tree]
    for parent in parents:
        arguments.extend(["-p", parent])
    return history._run(
        arguments,
        write=True,
        input_bytes=b"Forged history commit\n",
        extra_environment=history._identity_environment(),
    ).strip()


def _git_supports_sha256(tmp_path: Path) -> bool:
    target = tmp_path / "sha256-probe.git"
    result = subprocess.run(
        [
            shutil_git(),
            "-c",
            f"init.templateDir={tmp_path / 'empty-template'}",
            "init",
            "--quiet",
            "--bare",
            "--object-format=sha256",
            str(target),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "LC_ALL": "C",
        },
        timeout=10,
        check=False,
    )
    return result.returncode == 0


def shutil_git() -> str:
    import shutil

    value = shutil.which("git")
    if value is None:
        pytest.skip("Git is unavailable")
    return value


def test_initializes_sha256_when_host_git_supports_it(tmp_path: Path):
    (tmp_path / "empty-template").mkdir()
    supports_sha256 = _git_supports_sha256(tmp_path)
    history = _history(tmp_path)
    commit = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec(), _artifact()],
        generation="ver-0000",
        message="Initial enclosure",
    )

    if supports_sha256:
        assert history.object_format == "sha256"
        assert len(commit.oid) == 64
    else:
        assert history.object_format == "sha1"
        assert len(commit.oid) == 40
    assert history.capabilities.oid_length == len(commit.oid)
    assert history.git_dir != Path.cwd() / ".git"
    assert history.git_dir.parent == history.root
    assert history.git_dir.name == "repository.git"


def test_git_environment_disables_optional_locks():
    assert DesignHistoryRepository._base_environment()["GIT_OPTIONAL_LOCKS"] == "0"


def test_canonical_authored_hash_repeats_and_real_change_gets_new_commit(tmp_path: Path):
    history = _history(tmp_path)
    base_entities = [_project(), _spec(), _artifact()]
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=base_entities,
        generation="ver-0000",
        message="Initial enclosure",
    )
    history.create_branch("repeat", from_oid=base.oid)
    repeat = _commit(
        history,
        branch="repeat",
        expected_tip=base.oid,
        entities=base_entities,
        generation="ver-0001",
        message="Record the same authored state",
    )
    changed = _commit(
        history,
        branch="main",
        expected_tip=base.oid,
        entities=[_project(), _spec(width_mm=84.0), _artifact(DIGEST_B)],
        generation="ver-0002",
        message="Widen enclosure",
    )

    base_snapshot = history.checkout_oid(base.oid)
    repeat_snapshot = history.checkout_oid(repeat.oid)
    changed_snapshot = history.checkout_oid(changed.oid)
    assert (
        base_snapshot.manifest["authored_state_sha256"]
        == repeat_snapshot.manifest["authored_state_sha256"]
    )
    assert (
        changed_snapshot.manifest["authored_state_sha256"]
        != base_snapshot.manifest["authored_state_sha256"]
    )
    assert changed.oid != base.oid
    assert history.tip("repeat") == repeat.oid
    assert history.tip("main") == changed.oid


def test_authored_projection_keeps_interface_and_solver_transform_identity(tmp_path: Path):
    history = _history(tmp_path)
    commit = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[
            _project(),
            Requirement(
                id="req-mount",
                text="Mount the enclosure",
                kind="interface",
                generation="ver-0000",
                evaluation_status=EngineeringStatus.PASS,
                evidence_ids=["val-mount"],
            ),
            Frame(id="frm-world", name="world"),
            Frame(
                id="frm-shell",
                name="shell",
                parent="frm-world",
                transform_to_parent="xf-shell",
            ),
            Transform(
                id="xf-shell",
                translation_mm=(12.0, 3.0, 4.0),
                derived_from={"mate": "mate-shell"},
                solved=True,
            ),
            Interface(
                id="ifc-shell-mount",
                component="cmp-shell",
                kind="hole_pattern",
                frame="frm-shell",
                stable_key="shell/mount",
            ),
        ],
        generation="ver-0000",
        message="Record solved enclosure",
    )

    snapshot = history.checkout_oid(commit.oid)
    authored = {entity.id: entity for entity in snapshot.authored_entities}
    assert "ifc-shell-mount" in authored
    assert authored["frm-shell"].transform_to_parent == "xf-shell"
    transform = authored["xf-shell"]
    assert transform.derived_from == {"mate": "mate-shell"}
    assert transform.translation_mm == (0.0, 0.0, 0.0)
    assert transform.rotation_quat == (1.0, 0.0, 0.0, 0.0)
    assert transform.solved is False
    requirement = authored["req-mount"]
    assert requirement.generation is None
    assert requirement.evaluation_status == EngineeringStatus.NOT_EVALUATED
    assert requirement.evidence_ids == []


def test_invalid_constructed_entity_never_advances_branch(tmp_path: Path):
    history = _history(tmp_path)
    invalid = PartSpec.model_construct(id="spec-invalid", component="cmp-shell")

    with pytest.raises(InvalidHistoryInput, match="invalid entity"):
        _commit(
            history,
            branch="main",
            expected_tip=None,
            entities=[_project(), invalid],
            generation="ver-0000",
            message="Must not commit",
        )

    assert history.tip("main") is None


@pytest.mark.parametrize(
    ("entities", "message"),
    [
        ([_spec()], "exactly one project entity"),
        (
            [_project().model_copy(update={"id": "prj-another-project"})],
            "does not match its repository",
        ),
        (
            [
                _project(),
                _project().model_copy(update={"id": "prj-another-project"}),
            ],
            "exactly one project entity",
        ),
    ],
)
def test_commit_requires_one_repository_project_entity(tmp_path: Path, entities, message: str):
    history = _history(tmp_path)

    with pytest.raises(InvalidHistoryInput, match=message):
        _commit(
            history,
            branch="main",
            expected_tip=None,
            entities=entities,
            generation="ver-0000",
            message="Invalid project binding",
        )

    assert history.tip("main") is None


@pytest.mark.parametrize(
    ("entities", "message"),
    [
        ([_spec()], "exactly one project entity"),
        (
            [_project().model_copy(update={"id": "prj-another-project"})],
            "does not match its repository",
        ),
        (
            [
                _project(),
                _project().model_copy(update={"id": "prj-another-project"}),
            ],
            "exactly one project entity",
        ),
    ],
)
def test_checkout_rejects_forged_project_entity_binding(tmp_path: Path, entities, message: str):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    forged = _forge_canonical_commit(
        history,
        template_oid=base.oid,
        entities=entities,
    )

    with pytest.raises(HistoryIntegrityError, match=message):
        history.checkout_oid(forged)


def test_branch_creation_rejects_noncanonical_source_before_publishing_ref(
    tmp_path: Path,
):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    forged = _forge_canonical_commit(
        history,
        template_oid=base.oid,
        entities=[_project().model_copy(update={"id": "prj-another-project"})],
    )

    with pytest.raises(HistoryIntegrityError, match="does not match its repository"):
        history.create_branch("forged", from_oid=forged)

    assert history.tip("forged") is None


def test_branch_creation_enforces_ref_capacity_and_preserves_idempotency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    monkeypatch.setattr(history_module, "MAX_REFS", 1)

    assert history.create_branch("main", from_oid=base.oid).tip == base.oid
    with pytest.raises(HistoryIntegrityError, match="design branch limit"):
        history.create_branch("overflow", from_oid=base.oid)

    assert history.tip("overflow") is None
    assert [(branch.name, branch.tip) for branch in history.branches()] == [
        ("main", base.oid)
    ]


def test_branch_creation_rejects_multiply_linked_admission_lock(tmp_path: Path):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    admission_lock = history.root / ".design-ref-admission.lock"
    outside = tmp_path / "outside-admission-lock"
    os.link(admission_lock, outside)

    with pytest.raises(HistoryIntegrityError, match="singly linked regular file"):
        history.create_branch("blocked", from_oid=base.oid)

    assert history.tip("blocked") is None


def test_write_rejects_noncanonical_parent_and_operation_combinations(tmp_path: Path):
    history = _history(tmp_path)
    first = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="First",
    )
    second = _commit(
        history,
        branch="main",
        expected_tip=first.oid,
        entities=[_project(), _spec(width_mm=81.0)],
        generation="ver-0001",
        message="Second",
    )
    third = _commit(
        history,
        branch="main",
        expected_tip=second.oid,
        entities=[_project(), _spec(width_mm=82.0)],
        generation="ver-0002",
        message="Third",
    )
    cases = [
        ((first.oid, second.oid, third.oid), "commit", "ver-0003", DIGEST_A),
        ((first.oid, second.oid), "commit", "ver-0003", DIGEST_A),
        ((first.oid, second.oid), "merge", "ver-0003", DIGEST_A),
        ((first.oid,), "merge", None, None),
    ]

    for parents, operation, generation, state_hash in cases:
        with pytest.raises(InvalidHistoryInput):
            history._commit_snapshot(
                branch="main",
                expected_tip=third.oid,
                parents=parents,
                entities=[_project(), _spec()],
                message="Invalid graph semantics",
                source_generation=generation,
                source_state_hash=state_hash,
                state_hash_algorithm="canonical-json-v2",
                actor=None,
                metadata=None,
                operation=operation,
                invalidated_entities=(),
            )


def test_checkout_rejects_noncanonical_parent_and_operation_combinations(
    tmp_path: Path,
):
    history = _history(tmp_path)
    first = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="First",
    )
    second = _commit(
        history,
        branch="main",
        expected_tip=first.oid,
        entities=[_project(), _spec(width_mm=81.0)],
        generation="ver-0001",
        message="Second",
    )
    third = _commit(
        history,
        branch="main",
        expected_tip=second.oid,
        entities=[_project(), _spec(width_mm=82.0)],
        generation="ver-0002",
        message="Third",
    )
    forged_three_parent = _forge_canonical_commit(
        history,
        template_oid=first.oid,
        parents=(first.oid, second.oid, third.oid),
    )
    forged_ordinary_merge_shape = _forge_canonical_commit(
        history,
        template_oid=first.oid,
        parents=(first.oid, second.oid),
    )
    forged_generation_bound_merge = _forge_canonical_commit(
        history,
        template_oid=first.oid,
        parents=(first.oid, second.oid),
        manifest_updates={"operation": "merge"},
    )
    forged_one_parent_merge = _forge_canonical_commit(
        history,
        template_oid=first.oid,
        parents=(first.oid,),
        manifest_updates={
            "operation": "merge",
            "source_generation": None,
            "source_state_hash": None,
        },
    )

    for oid, message in (
        (forged_three_parent, "at most two parents"),
        (forged_ordinary_merge_shape, "two-parent commits must use the merge"),
        (forged_generation_bound_merge, "cannot bind a linear source generation"),
        (forged_one_parent_merge, "require exactly two parents"),
    ):
        with pytest.raises(HistoryIntegrityError, match=message):
            history.checkout_oid(oid)


def test_invalid_manifest_entity_id_is_reported_as_integrity_failure(tmp_path: Path):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    records = [dict(record) for record in history.checkout_oid(base.oid).manifest["entity_records"]]
    records[0]["id"] = "."
    forged = _forge_canonical_commit(
        history,
        template_oid=base.oid,
        manifest_updates={"entity_records": records},
    )

    with pytest.raises(HistoryIntegrityError, match="record ID is not path-safe"):
        history.checkout_oid(forged)


def test_same_branch_merge_is_rejected_without_advancing_tip(tmp_path: Path):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )

    with pytest.raises(InvalidHistoryInput, match="distinct branches"):
        history.preview_merge("main", "main")
    with pytest.raises(InvalidHistoryInput, match="distinct branches"):
        history.merge(
            ours_branch="main",
            theirs_branch="main",
            expected_ours_tip=base.oid,
            message="Invalid self merge",
        )

    assert history.tip("main") == base.oid


def test_divergent_named_branches_have_independent_tips_and_merge_base(tmp_path: Path):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    history.create_branch("mounting/left", from_oid=base.oid)
    history.create_branch("mounting/right", from_oid=base.oid)
    left = _commit(
        history,
        branch="mounting/left",
        expected_tip=base.oid,
        entities=[_project(), _spec(mount_x_mm=14.0)],
        generation="ver-0001",
        message="Move left mounting axis",
    )
    right = _commit(
        history,
        branch="mounting/right",
        expected_tip=base.oid,
        entities=[_project(), _spec(mount_y_mm=16.0)],
        generation="ver-0002",
        message="Move right mounting axis",
    )

    assert history.tip("main") == base.oid
    assert history.tip("mounting/left") == left.oid
    assert history.tip("mounting/right") == right.oid
    assert history.merge_bases(left.oid, right.oid) == (base.oid,)
    assert {branch.name for branch in history.branches()} == {
        "main",
        "mounting/left",
        "mounting/right",
    }


def test_compare_and_swap_rejects_stale_writer_without_moving_tip(tmp_path: Path):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    winner = _commit(
        history,
        branch="main",
        expected_tip=base.oid,
        entities=[_project(), _spec(width_mm=82.0)],
        generation="ver-0001",
        message="Winning writer",
    )

    with pytest.raises(RefConflictError) as raised:
        _commit(
            history,
            branch="main",
            expected_tip=base.oid,
            entities=[_project(), _spec(width_mm=99.0)],
            generation="ver-0002",
            message="Stale writer",
        )

    assert raised.value.expected_oid == base.oid
    assert raised.value.actual_oid == winner.oid
    assert len(raised.value.attempted_oid) == history.oid_length
    assert history.tip("main") == winner.oid
    assert history.verify_integrity()["status"] == "ok"


def test_cas_reconciles_deadline_reported_after_successful_ref_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    original_run = history._run
    expiring_refs = {
        history._branch_ref("deadline-branch"),
        history._branch_ref("main"),
    }
    expired: set[str] = set()

    def expire_after_successful_update(arguments, **kwargs):
        value = original_run(arguments, **kwargs)
        updated_refs = expiring_refs.intersection(arguments)
        if arguments[0] == "update-ref" and updated_refs - expired:
            expired.update(updated_refs)
            raise HistoryIntegrityError("history operation exceeded its overall deadline")
        return value

    monkeypatch.setattr(history, "_run", expire_after_successful_update)

    branch = history.create_branch("deadline-branch", from_oid=base.oid)
    committed = _commit(
        history,
        branch="main",
        expected_tip=base.oid,
        entities=[_project(), _spec(width_mm=82.0)],
        generation="ver-0001",
        message="Committed at the deadline",
    )

    assert expired == expiring_refs
    assert branch.tip == base.oid
    assert history.tip("deadline-branch") == base.oid
    assert history.tip("main") == committed.oid


def test_symbolic_design_refs_are_rejected_even_when_dangling(tmp_path: Path):
    history = _history(tmp_path)
    _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    history._run(
        [
            "symbolic-ref",
            history._branch_ref("alias/live"),
            history._branch_ref("main"),
        ],
        write=True,
    )
    history._run(
        [
            "symbolic-ref",
            history._branch_ref("alias/dangling"),
            "refs/heads/outside",
        ],
        write=True,
    )

    for branch in ("alias/live", "alias/dangling"):
        with pytest.raises(HistoryIntegrityError, match="symbolic design refs"):
            history.tip(branch)
    with pytest.raises(HistoryIntegrityError, match="symbolic design refs"):
        history.branches()
    with pytest.raises(HistoryIntegrityError, match="symbolic design refs"):
        history.verify_integrity()


def test_cas_cannot_follow_symbolic_ref_created_after_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    history.create_branch("alias", from_oid=base.oid)
    alias_ref = history._branch_ref("alias")
    main_ref = history._branch_ref("main")
    original_run = history._run
    injected = False

    def inject_symbolic_ref(arguments, **kwargs):
        nonlocal injected
        if not injected and arguments[0] == "update-ref" and alias_ref in arguments:
            injected = True
            original_run(["symbolic-ref", alias_ref, main_ref], write=True)
        return original_run(arguments, **kwargs)

    monkeypatch.setattr(history, "_run", inject_symbolic_ref)
    committed = _commit(
        history,
        branch="alias",
        expected_tip=base.oid,
        entities=[_project(), _spec(width_mm=82.0)],
        generation="ver-0001",
        message="Race-safe alias update",
    )

    assert injected is True
    assert history.tip("main") == base.oid
    assert history.tip("alias") == committed.oid
    with pytest.raises(GitCommandError):
        original_run(["symbolic-ref", "-q", alias_ref])


def test_branch_creation_never_follows_dangling_symbolic_ref_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    alias_ref = history._branch_ref("alias")
    outside_ref = "refs/heads/outside"
    original_run = history._run
    injected = False

    def inject_dangling_symbolic_ref(arguments, **kwargs):
        nonlocal injected
        if not injected and arguments[0] == "update-ref" and alias_ref in arguments:
            injected = True
            original_run(["symbolic-ref", alias_ref, outside_ref], write=True)
        return original_run(arguments, **kwargs)

    monkeypatch.setattr(history, "_run", inject_dangling_symbolic_ref)
    try:
        created = history.create_branch("alias", from_oid=base.oid)
    except HistoryIntegrityError as exc:
        # Git 2.52+ refuses to clobber a dangling symref. Older Git safely
        # replaces the alias itself because --no-deref is set. Both outcomes
        # preserve the security contract as long as the target is untouched.
        assert str(exc) == "history ref publication outcome could not be verified"
        assert (
            original_run(["symbolic-ref", "-q", alias_ref]).strip() == outside_ref
        )
    else:
        assert created.tip == base.oid
        assert history.tip("alias") == base.oid
        with pytest.raises(GitCommandError):
            original_run(["symbolic-ref", "-q", alias_ref])

    assert injected is True
    assert original_run(["for-each-ref", "--format=%(refname)", outside_ref]).strip() == ""


def test_branch_apis_reject_refs_that_point_to_non_commits(tmp_path: Path):
    history = _history(tmp_path)
    _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    blob_oid = history._write_blob(b"not a commit\n")
    (history.git_dir / "refs" / "heads" / "design" / "main").write_text(
        blob_oid + "\n", encoding="ascii"
    )

    with pytest.raises(HistoryIntegrityError, match="point directly to commits"):
        history.tip("main")
    with pytest.raises(HistoryIntegrityError, match="point directly to commits"):
        history.branches()
    with pytest.raises(
        HistoryIntegrityError, match="point directly to commits|object integrity"
    ):
        history.verify_integrity()


def test_interrupted_publish_leaves_prior_ref_and_reopens_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )

    def crash_before_ref(*args, **kwargs):
        raise RuntimeError("simulated process loss before atomic ref update")

    monkeypatch.setattr(history, "_update_branch_cas", crash_before_ref)
    with pytest.raises(RuntimeError, match="process loss"):
        _commit(
            history,
            branch="main",
            expected_tip=base.oid,
            entities=[_project(), _spec(depth_mm=64.0)],
            generation="ver-0001",
            message="Interrupted",
        )
    monkeypatch.undo()

    reopened = DesignHistoryRepository(history.root)
    assert reopened.tip("main") == base.oid
    assert reopened.checkout_branch("main").oid == base.oid
    assert reopened.verify_integrity()["commits"] == 1


def test_verify_uses_remaining_repository_deadline_for_every_git_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    history = DesignHistoryRepository.for_project(
        tmp_path / "design-history",
        "prj-enclosure-history",
        timeout_seconds=60.0,
    )
    _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    monkeypatch.setattr(history_module, "MAX_VERIFY_SECONDS", 5.0)
    original_run_external = history._run_external_git
    observed: list[tuple[tuple[str, ...], float]] = []

    def record_timeout(git_path, arguments, **kwargs):
        observed.append((tuple(arguments), kwargs["timeout_seconds"]))
        return original_run_external(git_path, arguments, **kwargs)

    monkeypatch.setattr(history, "_run_external_git", record_timeout)

    assert history.verify_integrity()["status"] == "ok"
    assert observed
    assert all(0 < timeout < 5.0 for _arguments, timeout in observed)
    for command in ("fsck", "for-each-ref", "rev-list", "cat-file", "ls-tree"):
        assert any(command in arguments for arguments, _timeout in observed)


def test_verify_fails_when_an_early_git_call_consumes_the_overall_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    history = DesignHistoryRepository.for_project(
        tmp_path / "design-history",
        "prj-enclosure-history",
        timeout_seconds=60.0,
    )
    _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    monkeypatch.setattr(history_module, "MAX_VERIFY_SECONDS", 0.01)
    original_run_external = history._run_external_git
    calls = 0

    def consume_deadline(git_path, arguments, **kwargs):
        nonlocal calls
        calls += 1
        result = original_run_external(git_path, arguments, **kwargs)
        if calls == 1:
            time.sleep(0.03)
        return result

    monkeypatch.setattr(history, "_run_external_git", consume_deadline)

    started = time.monotonic()
    with pytest.raises(HistoryIntegrityError, match="overall deadline"):
        history.verify_integrity()
    assert time.monotonic() - started < 1.0


def test_log_exposes_only_valid_recorded_source_run_attribution(tmp_path: Path):
    history = _history(tmp_path)
    attributed = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Attributed",
        metadata={"source_run_id": "run_0123-valid"},
    )
    unattributed = _commit(
        history,
        branch="main",
        expected_tip=attributed.oid,
        entities=[_project(), _spec(width_mm=82.0)],
        generation="ver-0001",
        message="Invalid attribution remains opaque",
        metadata={"source_run_id": "../private/path"},
    )

    assert attributed.source_run_id == "run_0123-valid"
    assert unattributed.source_run_id is None
    commits = history.log("main")
    assert commits[0].source_run_id is None
    assert commits[1].source_run_id == "run_0123-valid"


def test_log_uses_one_deadline_for_ref_enumeration_checkout_and_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    history = DesignHistoryRepository.for_project(
        tmp_path / "design-history",
        "prj-enclosure-history",
        timeout_seconds=60.0,
    )
    _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    monkeypatch.setattr(history_module, "MAX_VERIFY_SECONDS", 5.0)
    original_run_external = history._run_external_git
    observed: list[tuple[tuple[str, ...], float]] = []

    def record_timeout(git_path, arguments, **kwargs):
        observed.append((tuple(arguments), kwargs["timeout_seconds"]))
        return original_run_external(git_path, arguments, **kwargs)

    monkeypatch.setattr(history, "_run_external_git", record_timeout)

    commits = history.log("main")
    assert [commit.oid for commit in commits]
    assert all(0 < timeout < 5.0 for _arguments, timeout in observed)
    for command in ("for-each-ref", "rev-list", "cat-file", "ls-tree", "show"):
        assert any(command in arguments for arguments, _timeout in observed)


def test_verified_authored_restore_reopens_and_invalidates_derived_truth(tmp_path: Path):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[
            _project(runs=["run-enclosure"], head_version="ver-0000"),
            _spec(),
            _artifact(),
            _approval(),
        ],
        generation="ver-0000",
        message="Measured base",
    )
    reopened = DesignHistoryRepository(history.root)
    store = StateStore(tmp_path / "mutable-state")
    store.save(Transform(id="xf-unrelated", translation_mm=(99.0, 0.0, 0.0)))

    result = reopened.restore_authored_to_store(oid=base.oid, store=store)

    restored = {entity.id: entity for entity in store.all_entities()}
    assert set(restored) == {"prj-enclosure-history", "spec-enclosure-shell"}
    assert restored["prj-enclosure-history"].runs == []
    assert restored["prj-enclosure-history"].head_version is None
    assert restored["spec-enclosure-shell"].geometry_artifact is None
    assert result["requires_regeneration"] is True
    assert "art-enclosure-step" in result["invalidated_entities"]
    assert "apv-enclosure-design" in result["invalidated_entities"]


@pytest.mark.parametrize(
    "name",
    [
        "-option",
        "../escape",
        "feature@{1}",
        "Feature",
        "has space",
        "double//slash",
        "trailing/",
        "a" * 64,
    ],
)
def test_rejects_hostile_branch_names(tmp_path: Path, name: str):
    history = _history(tmp_path)
    with pytest.raises(InvalidHistoryInput):
        history.tip(name)


def test_rejects_revision_expressions_and_entity_paths(tmp_path: Path):
    history = _history(tmp_path)
    with pytest.raises(InvalidHistoryInput):
        history.checkout_oid("HEAD~1")
    with pytest.raises(InvalidHistoryInput):
        history.checkout_oid("a" * (history.oid_length - 1))

    hostile = Project.model_construct(
        id="../escape",
        title="hostile",
        created_at="2026-07-17T00:00:00Z",
        job_class="electronics_enclosure",
        requirements=[],
        components=[],
        assembly_root=None,
        runs=[],
        head_version=None,
    )
    with pytest.raises(InvalidHistoryInput, match="path-safe"):
        _commit(
            history,
            branch="main",
            expected_tip=None,
            entities=[hostile],
            generation="ver-0000",
            message="Hostile path",
        )


def test_reference_transaction_hook_is_never_executed(tmp_path: Path):
    history = _history(tmp_path)
    hooks = history.git_dir / "hooks"
    hooks.mkdir(exist_ok=True)
    marker = tmp_path / "hook-ran"
    hook = hooks / "reference-transaction"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n", encoding="utf-8")
    hook.chmod(0o700)

    commit = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Hookless commit",
    )

    assert history.tip("main") == commit.oid
    assert not marker.exists()
    assert (history.git_dir / "logs" / "refs" / "heads" / "design" / "main").is_file()


def test_rejects_caller_modified_local_git_config(tmp_path: Path):
    history = _history(tmp_path)
    config = history.git_dir / "config"
    with config.open("a", encoding="utf-8") as file:
        file.write("\n[include]\n\tpath = /tmp/hostile-history-config\n")

    with pytest.raises(HistoryIntegrityError, match="config key"):
        DesignHistoryRepository(history.root)


def test_rejects_git_common_directory_redirection(tmp_path: Path):
    history = _history(tmp_path)
    _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    (history.git_dir / "commondir").write_text("../redirected.git\n", encoding="utf-8")

    with pytest.raises(HistoryIntegrityError, match="forbidden indirection"):
        history.verify_integrity()


def test_rejects_symbolic_link_history_root(tmp_path: Path):
    history = _history(tmp_path)
    alias = tmp_path / "history-alias"
    alias.symlink_to(history.root, target_is_directory=True)

    with pytest.raises(HistoryIntegrityError, match="symbolic link"):
        DesignHistoryRepository(alias)


def test_for_project_rejects_symbolic_storage_root_without_following_it(
    tmp_path: Path,
):
    outside = tmp_path / "outside"
    outside.mkdir()
    storage_alias = tmp_path / "design-history"
    storage_alias.symlink_to(outside, target_is_directory=True)

    with pytest.raises(HistoryIntegrityError, match="storage root"):
        DesignHistoryRepository.for_project(
            storage_alias,
            "prj-enclosure-history",
        )

    assert not (outside / "prj-enclosure-history").exists()


@pytest.mark.parametrize("component", ["objects", "design-refs"])
def test_operations_reject_symlinked_git_storage_directories(tmp_path: Path, component: str):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    if component == "objects":
        path = history.git_dir / "objects"
        moved = history.git_dir / "objects-real"
    else:
        path = history.git_dir / "refs" / "heads" / "design"
        moved = history.git_dir / "refs" / "heads" / "design-real"
    path.rename(moved)
    path.symlink_to(moved, target_is_directory=True)

    with pytest.raises(HistoryIntegrityError, match="storage path"):
        _commit(
            history,
            branch="main",
            expected_tip=base.oid,
            entities=[_project(), _spec(width_mm=83.0)],
            generation="ver-0001",
            message="Must not follow storage links",
        )


def test_commit_rejects_symlinked_design_reflog(tmp_path: Path):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    reflog = history.git_dir / "logs" / "refs" / "heads" / "design" / "main"
    moved = reflog.with_name("main-real")
    reflog.rename(moved)
    reflog.symlink_to(moved)

    with pytest.raises(HistoryIntegrityError, match="reflog namespace cannot contain links"):
        _commit(
            history,
            branch="main",
            expected_tip=base.oid,
            entities=[_project(), _spec(width_mm=83.0)],
            generation="ver-0001",
            message="Must not follow reflog links",
        )


def test_commit_rejects_hardlinked_design_reflog_without_mutating_target(
    tmp_path: Path,
):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    reflog = history.git_dir / "logs" / "refs" / "heads" / "design" / "main"
    outside = tmp_path / "outside-reflog"
    os.link(reflog, outside)
    outside_before = outside.read_bytes()
    assert reflog.stat().st_nlink == 2

    with pytest.raises(HistoryIntegrityError, match="reflog entries cannot be hard links"):
        _commit(
            history,
            branch="main",
            expected_tip=base.oid,
            entities=[_project(), _spec(width_mm=83.0)],
            generation="ver-0001",
            message="Must not append through reflog hardlinks",
        )

    assert outside.read_bytes() == outside_before
    assert (
        history.git_dir / "refs" / "heads" / "design" / "main"
    ).read_text(encoding="ascii").strip() == base.oid


def test_integrity_rejects_symlinked_packed_refs(tmp_path: Path):
    history = _history(tmp_path)
    outside = tmp_path / "outside-packed-refs"
    outside.write_text("", encoding="utf-8")
    (history.git_dir / "packed-refs").symlink_to(outside)

    with pytest.raises(HistoryIntegrityError, match="packed refs must be a regular file"):
        history.verify_integrity()


def test_manifest_artifact_pointer_fields_are_recomputed(tmp_path: Path):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec(), _artifact()],
        generation="ver-0000",
        message="Base",
    )
    snapshot = history.checkout_oid(base.oid)
    manifest = dict(snapshot.manifest)
    manifest["parents"] = [base.oid]
    manifest["artifact_pointers"] = [
        {**manifest["artifact_pointers"][0], "size_bytes": 999_999}
    ]
    manifest_bytes = (
        json.dumps(
            manifest,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode()
    manifest_oid = history._write_blob(manifest_bytes)
    entity_line = history._run(["ls-tree", base.oid, "entities"]).strip()
    _mode, _kind, entity_tree_and_name = entity_line.split(" ", 2)
    entity_tree_oid, _name = entity_tree_and_name.split("\t", 1)
    forged_tree = history._write_tree(
        [
            ("100644", "blob", manifest_oid, "MANIFEST.json"),
            ("040000", "tree", entity_tree_oid, "entities"),
        ]
    )
    forged = history._run(
        ["commit-tree", forged_tree, "-p", base.oid],
        write=True,
        input_bytes=b"Forged pointer\n",
        extra_environment=history._identity_environment(),
    ).strip()

    with pytest.raises(HistoryIntegrityError, match="artifact pointer index"):
        history.checkout_oid(forged)


@pytest.mark.parametrize(
    ("location", "message"),
    [
        ("root", "root tree is not canonical"),
        ("entities", "entities tree may contain only direct regular blobs"),
    ],
)
def test_checkout_rejects_extra_empty_direct_subtrees(tmp_path: Path, location: str, message: str):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    snapshot = history.checkout_oid(base.oid)
    root_entries = {
        name: (mode, kind, oid) for mode, kind, oid, name in history._ls_tree_direct(base.oid)
    }
    manifest_blob = root_entries["MANIFEST.json"][2]
    entities_tree = root_entries["entities"][2]
    empty_tree = history._write_tree([])
    if location == "entities":
        entity_entries = [
            (
                "100644",
                "blob",
                record["git_blob_oid"],
                f"{record['id']}.json",
            )
            for record in snapshot.manifest["entity_records"]
        ]
        entity_entries.append(("040000", "tree", empty_tree, "empty"))
        entities_tree = history._write_tree(entity_entries)
    root_tree_entries = [
        ("100644", "blob", manifest_blob, "MANIFEST.json"),
        ("040000", "tree", entities_tree, "entities"),
    ]
    if location == "root":
        root_tree_entries.append(("040000", "tree", empty_tree, "extra-empty"))
    root_tree = history._write_tree(root_tree_entries)
    forged = history._run(
        ["commit-tree", root_tree],
        write=True,
        input_bytes=b"Extra empty subtree\n",
        extra_environment=history._identity_environment(),
    ).strip()

    with pytest.raises(HistoryIntegrityError, match=message):
        history.checkout_oid(forged)


def test_corruption_is_detected_by_git_and_lattice_verification(tmp_path: Path):
    history = _history(tmp_path)
    commit = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    snapshot = history.checkout_oid(commit.oid)
    blob_oid = snapshot.manifest["entity_records"][0]["git_blob_oid"]
    loose_object = history.git_dir / "objects" / blob_oid[:2] / blob_oid[2:]
    assert loose_object.is_file()
    loose_object.chmod(0o600)
    loose_object.write_bytes(b"corrupt")

    with pytest.raises(DesignHistoryError):
        history.verify_integrity()
    with pytest.raises((DesignHistoryError, HistoryIntegrityError)):
        history.checkout_oid(commit.oid)


def test_disjoint_feature_changes_merge_and_invalidate_evidence_and_approval(
    tmp_path: Path,
):
    history = _history(tmp_path)
    base_entities = [
        _project(runs=["run-enclosure"], head_version="ver-0000"),
        _spec(),
        _artifact(),
        _approval(),
    ]
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=base_entities,
        generation="ver-0000",
        message="Base",
    )
    history.create_branch("mounting/variant", from_oid=base.oid)
    ours = _commit(
        history,
        branch="main",
        expected_tip=base.oid,
        entities=[*base_entities[:1], _spec(mount_x_mm=14.0), *base_entities[2:]],
        generation="ver-0001",
        message="Move X mounting axis",
    )
    theirs = _commit(
        history,
        branch="mounting/variant",
        expected_tip=base.oid,
        entities=[*base_entities[:1], _spec(mount_y_mm=16.0), *base_entities[2:]],
        generation="ver-0002",
        message="Move Y mounting axis",
    )

    preview = history.preview_merge("main", "mounting/variant")
    assert preview.clean
    assert preview.base_oid == base.oid
    assert preview.ours_oid == ours.oid
    assert preview.theirs_oid == theirs.oid
    assert "art-enclosure-step" in preview.invalidated_entities
    assert "apv-enclosure-design" in preview.invalidated_entities
    merged = history.merge(
        ours_branch="main",
        theirs_branch="mounting/variant",
        expected_ours_tip=ours.oid,
        message="Merge orthogonal mounting changes",
    )
    snapshot = history.checkout_oid(merged.oid)
    spec = next(entity for entity in snapshot.entities if entity.id == "spec-enclosure-shell")
    assert spec.parameters["mount_x_mm"] == 14.0
    assert spec.parameters["mount_y_mm"] == 16.0
    assert spec.geometry_artifact is None
    assert not any(isinstance(entity, Artifact) for entity in snapshot.entities)
    assert not any(isinstance(entity, ApprovalDecision) for entity in snapshot.entities)
    assert snapshot.parents == (ours.oid, theirs.oid)


def test_same_field_and_delete_vs_modify_remain_explicit_conflicts(tmp_path: Path):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec()],
        generation="ver-0000",
        message="Base",
    )
    history.create_branch("mounting/variant", from_oid=base.oid)
    ours = _commit(
        history,
        branch="main",
        expected_tip=base.oid,
        entities=[_project(), _spec(width_mm=82.0)],
        generation="ver-0001",
        message="Width 82",
    )
    _commit(
        history,
        branch="mounting/variant",
        expected_tip=base.oid,
        entities=[_project(), _spec(width_mm=86.0)],
        generation="ver-0002",
        message="Width 86",
    )

    preview = history.preview_merge("main", "mounting/variant")
    assert not preview.clean
    assert any(
        conflict.entity_id == "spec-enclosure-shell"
        and conflict.path == "parameters.width_mm"
        and conflict.reason == "both_modified"
        for conflict in preview.conflicts
    )
    with pytest.raises(MergeConflictError):
        history.merge(
            ours_branch="main",
            theirs_branch="mounting/variant",
            expected_ours_tip=ours.oid,
            message="Must not silently merge",
        )
    assert history.tip("main") == ours.oid

    history.create_branch("deletion", from_oid=base.oid)
    deletion = _commit(
        history,
        branch="deletion",
        expected_tip=base.oid,
        entities=[_project()],
        generation="ver-0003",
        message="Delete shell",
    )
    history.create_branch("modified", from_oid=base.oid)
    _commit(
        history,
        branch="modified",
        expected_tip=base.oid,
        entities=[_project(), _spec(depth_mm=70.0)],
        generation="ver-0004",
        message="Modify shell",
    )
    delete_preview = history.preview_merge("deletion", "modified")
    assert delete_preview.ours_oid == deletion.oid
    assert any(
        conflict.entity_id == "spec-enclosure-shell"
        and conflict.reason == "deleted_vs_modified"
        for conflict in delete_preview.conflicts
    )


def test_enclosure_variants_compare_measured_consequences_and_restore_without_mutating_base(
    tmp_path: Path,
):
    history = _history(tmp_path)
    base = _commit(
        history,
        branch="main",
        expected_tip=None,
        entities=[_project(), _spec(), _artifact()],
        generation="ver-0000",
        message="Four-hole base mounting",
    )
    history.create_branch("mounting/left", from_oid=base.oid)
    history.create_branch("mounting/right", from_oid=base.oid)
    left_validation = ValidationResult(
        id="vr-mount-offset",
        check="mount_offset",
        severity="soft",
        status="warn",
        measured={"offset_mm": 12.0, "side": "left"},
        run="run-left",
    )
    right_validation = left_validation.model_copy(
        update={
            "measured": {"offset_mm": 18.0, "side": "right"},
            "run": "run-right",
        }
    )
    left = _commit(
        history,
        branch="mounting/left",
        expected_tip=base.oid,
        entities=[
            _project(),
            _spec(mounting_side="left", mount_x_mm=12.0),
            _artifact(DIGEST_A),
            left_validation,
        ],
        generation="ver-0001",
        message="Left-side mounting variant",
    )
    right = _commit(
        history,
        branch="mounting/right",
        expected_tip=base.oid,
        entities=[
            _project(),
            _spec(mounting_side="right", mount_x_mm=18.0),
            _artifact(DIGEST_B),
            right_validation,
        ],
        generation="ver-0002",
        message="Right-side mounting variant",
    )

    comparison = history.compare_oids(left.oid, right.oid)
    assert comparison["authored_state_changed"] is True
    assert comparison["artifact_changes"]
    assert comparison["artifact_changes"][0]["before"]["sha256"] == DIGEST_A
    assert comparison["artifact_changes"][0]["after"]["sha256"] == DIGEST_B
    assert comparison["measurement_changes"][0]["before"]["measured"]["offset_mm"] == 12.0
    assert comparison["measurement_changes"][0]["after"]["measured"]["offset_mm"] == 18.0
    assert history.tip("main") == base.oid

    restore = StateStore(tmp_path / "restored-left")
    result = history.restore_authored_to_store(oid=left.oid, store=restore)
    restored_spec = restore.load("spec-enclosure-shell")
    assert restored_spec.parameters["mounting_side"] == "left"
    assert restored_spec.geometry_artifact is None
    assert result["requires_regeneration"] is True
    assert history.tip("main") == base.oid
    assert history.checkout_oid(base.oid).manifest["source_generation"] == "ver-0000"
