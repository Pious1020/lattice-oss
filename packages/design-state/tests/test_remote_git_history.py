"""Provider-free and adversarial contracts for remote design history."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import stat
import threading
import time
from pathlib import Path

import pytest
import design_state.history as history_module
import design_state.remote_history as remote_history_module

from design_state import (
    Artifact,
    DesignHistoryRepository,
    GitCommandError,
    HistoryIntegrityError,
    InvalidHistoryInput,
    PartSpec,
    Project,
    RemoteBranchStatus,
    RemoteHistoryError,
    RemoteHistoryManager,
    RemoteOperationStore,
    RemoteSyncResult,
    parse_remote_url,
    remote_result_dict,
)


PROJECT_ID = "prj-remote-history"
ARTIFACT_DIGEST = hashlib.sha256(b"external-step-bytes").hexdigest()


def _project() -> Project:
    return Project(
        id=PROJECT_ID,
        title="Remote history fixture",
        created_at="2026-07-17T00:00:00Z",
        job_class="electronics_enclosure",
        components=["cmp-shell"],
        runs=[],
    )


def _spec(**parameters: object) -> PartSpec:
    values: dict[str, object] = {
        "width_mm": 80.0,
        "depth_mm": 60.0,
        "mount_x_mm": 10.0,
        "mount_y_mm": 10.0,
        "mounting_side": "base",
    }
    values.update(parameters)
    return PartSpec(
        id="spec-enclosure-shell",
        component="cmp-shell",
        description="Enclosure shell",
        must_satisfy_interfaces=[],
        template="enclosure_base",
        parameters=values,
        geometry_artifact="art-enclosure-step",
    )


def _artifact() -> Artifact:
    return Artifact(
        id="art-enclosure-step",
        run="run-enclosure",
        kind="step",
        path="artifacts/enclosure.step",
        sha256=ARTIFACT_DIGEST,
        size_bytes=len(b"external-step-bytes"),
        producer="att-enclosure",
        source_generation="ver-0000",
    )


def _history(
    tmp_path: Path,
    name: str,
    *,
    project_id: str = PROJECT_ID,
    prefer_sha256: bool = False,
) -> DesignHistoryRepository:
    return DesignHistoryRepository.initialize(
        tmp_path / name,
        project_id=project_id,
        prefer_sha256=prefer_sha256,
    )


def _commit(
    history: DesignHistoryRepository,
    *,
    branch: str = "main",
    expected_tip: str | None,
    generation: str,
    width_mm: float = 80.0,
    mount_x_mm: float = 10.0,
    description: str | None = None,
    include_artifact: bool = False,
):
    spec = _spec(width_mm=width_mm, mount_x_mm=mount_x_mm)
    if description is not None:
        spec = spec.model_copy(update={"description": description})
    entities = [_project(), spec]
    if include_artifact:
        entities.append(_artifact())
    return history.commit(
        branch=branch,
        expected_tip=expected_tip,
        entities=entities,
        message=f"Remote history {generation}",
        source_generation=generation,
        source_state_hash=hashlib.sha256(generation.encode()).hexdigest(),
        actor={"kind": "test", "name": "remote history contract"},
    )


def _manager(
    local: DesignHistoryRepository,
    remote: DesignHistoryRepository,
    *,
    name: str = "origin",
    **kwargs: object,
) -> RemoteHistoryManager:
    manager = RemoteHistoryManager(local, **kwargs)
    manager.configure_remote(
        name=name,
        url=remote.git_dir.as_uri(),
        expected_revision=None,
    )
    return manager


def _empty_invalid_commit(history: DesignHistoryRepository) -> str:
    tree = history._run(
        ["mktree"],
        write=True,
        input_bytes=b"",
    ).strip()
    return history._run(
        ["commit-tree", tree],
        write=True,
        input_bytes=b"Structurally invalid Lattice commit\n",
        extra_environment=history._identity_environment(),
    ).strip()


def _repository_fingerprint(root: Path) -> dict[str, tuple[str, int, str]]:
    result: dict[str, tuple[str, int, str]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            result[relative] = ("symlink", stat.S_IMODE(info.st_mode), os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            result[relative] = ("directory", stat.S_IMODE(info.st_mode), "")
        elif stat.S_ISREG(info.st_mode):
            result[relative] = (
                "file",
                stat.S_IMODE(info.st_mode),
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        else:
            result[relative] = ("special", stat.S_IMODE(info.st_mode), "")
    return result


@pytest.mark.parametrize(
    "url",
    [
        "/tmp/repository.git",
        "../repository.git",
        "host.example:team/repository.git",
        "ext::sh -c whoami",
        "git://example.com/team/repository.git",
        "FILE:///tmp/repository.git",
        "file://localhost/tmp/repository.git",
        "file:///tmp/not-a-product-repository",
        "file:///tmp/../tmp/repository.git",
        "https://user@example.com/team/repository.git",
        "https://example.com/team/repository.git?token=secret",
        "https://example.com/team/repository.git#fragment",
        "https://example.com/team%2frepository.git",
        "https://example.com/team\\repository.git",
        "https:///team/repository.git",
        "https://example.com:invalid/team/repository.git",
        "https://example.com",
        "https://example.com/team/repository.git\n",
        "https://[bad/repository.git",
        "https://evil!host/team/repository.git",
        "https://example.com/a//repository.git",
        "https://example.com/a/./repository.git",
    ],
)
def test_remote_url_parser_rejects_ambiguous_command_and_secret_forms(url: str):
    with pytest.raises(InvalidHistoryInput):
        parse_remote_url(url)


def test_remote_url_parser_normalizes_network_urls_and_redacts_paths(tmp_path: Path):
    file_path = tmp_path / "private-segment" / "repository.git"
    file_value = parse_remote_url(file_path.as_uri())
    https_value = parse_remote_url("https://EXAMPLE.com/private/team/repository.git")
    ssh_value = parse_remote_url("ssh://Example.com:2222/private/team/repository.git")

    assert file_value.normalized_url == file_path.as_uri()
    assert file_value.display_url == "local Lattice history · repository.git"
    assert str(tmp_path) not in file_value.display_url
    assert https_value.normalized_url == "https://example.com/private/team/repository.git"
    assert https_value.display_url == "https://example.com/…/repository.git"
    assert "private" not in https_value.display_url
    assert https_value.capability == "authentication_required"
    assert ssh_value.normalized_url == (
        "ssh://example.com:2222/private/team/repository.git"
    )
    assert ssh_value.display_url == "ssh://example.com:2222/…/repository.git"
    assert ssh_value.capability == "capability_unavailable"


@pytest.mark.parametrize(
    "name",
    ["", "Origin", "1origin", "origin_name", "origin/other", ".", "a" * 33],
)
def test_remote_names_are_closed_values(tmp_path: Path, name: str):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    manager = RemoteHistoryManager(local)

    with pytest.raises(InvalidHistoryInput):
        manager.configure_remote(
            name=name,
            url=remote.git_dir.as_uri(),
            expected_revision=None,
        )

    assert not manager.config_path.exists()


def test_public_configuration_and_errors_never_echo_file_paths_or_userinfo(
    tmp_path: Path,
):
    local = _history(tmp_path, "local")
    missing = tmp_path / "private-token" / "repository.git"
    manager = RemoteHistoryManager(local)
    configured = manager.configure_remote(
        name="origin",
        url=missing.as_uri(),
        expected_revision=None,
    )

    assert configured.display_url == "local Lattice history · repository.git"
    assert not hasattr(configured, "url")
    assert str(tmp_path) not in repr(configured)
    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin")
    assert raised.value.code == "remote_unreachable"
    serialized = json.dumps(raised.value.as_dict(), sort_keys=True)
    assert "private-token" not in serialized
    assert str(tmp_path) not in serialized

    secret_url = "https://user:super-secret@example.com/team/repository.git"
    with pytest.raises(InvalidHistoryInput) as invalid:
        parse_remote_url(secret_url)
    assert "super-secret" not in str(invalid.value)


def test_remote_sidecar_is_canonical_reopenable_revisioned_and_removable(
    tmp_path: Path,
):
    local = _history(tmp_path, "local")
    first_remote = _history(tmp_path, "remote-one")
    second_remote = _history(tmp_path, "remote-two")
    local_tip = _commit(
        local,
        expected_tip=None,
        generation="ver-0000",
    )
    manager = RemoteHistoryManager(local)

    first = manager.configure_remote(
        name="origin",
        url=first_remote.git_dir.as_uri(),
        expected_revision=None,
    )
    first_bytes = manager.config_path.read_bytes()
    assert first.revision == 1
    assert stat.S_IMODE(manager.config_path.stat().st_mode) == 0o600
    assert first_bytes == (
        json.dumps(
            json.loads(first_bytes),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        + "\n"
    ).encode()

    unchanged = manager.configure_remote(
        name="origin",
        url=first_remote.git_dir.as_uri(),
        expected_revision=1,
    )
    assert unchanged.revision == 1
    assert manager.config_path.read_bytes() == first_bytes

    changed = manager.configure_remote(
        name="origin",
        url=second_remote.git_dir.as_uri(),
        expected_revision=1,
    )
    assert changed.revision == 2
    with pytest.raises(RemoteHistoryError) as stale:
        manager.configure_remote(
            name="origin",
            url=first_remote.git_dir.as_uri(),
            expected_revision=1,
        )
    assert stale.value.code == "operation_conflict"
    assert stale.value.details == {"remote": "origin", "actual_revision": 2}

    reopened = RemoteHistoryManager(DesignHistoryRepository(local.root))
    assert reopened.list_remotes() == (changed,)
    local.update_tracking_refs(
        "origin",
        updates={"main": (local_tip.oid, None)},
        reason="remote sidecar removal fixture",
    )
    with pytest.raises(RemoteHistoryError) as stale_remove:
        reopened.remove_remote(name="origin", expected_revision=1)
    assert stale_remove.value.code == "operation_conflict"
    reopened.remove_remote(name="origin", expected_revision=2)

    assert reopened.list_remotes() == ()
    assert local.tracking_tip("origin", "main") is None
    assert local.tip("main") == local_tip.oid


def test_replacing_remote_url_clears_previous_endpoint_sync_metadata(tmp_path: Path):
    local = _history(tmp_path, "local")
    first_remote = _history(tmp_path, "first-remote")
    second_remote = _history(tmp_path, "second-remote")
    _commit(first_remote, expected_tip=None, generation="ver-first")
    manager = _manager(local, first_remote)
    manager.fetch(remote="origin", branch="main")
    assert manager.list_remotes()[0].last_success is not None

    replaced = manager.configure_remote(
        name="origin",
        url=second_remote.git_dir.as_uri(),
        expected_revision=1,
    )

    assert replaced.revision == 2
    assert replaced.last_attempt is None
    assert replaced.last_success is None


def test_remote_sidecar_rejects_failed_result_as_last_success(tmp_path: Path):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    _commit(remote, expected_tip=None, generation="ver-remote")
    manager = _manager(local, remote)
    manager.fetch(remote="origin", branch="main")

    document = json.loads(manager.config_path.read_text(encoding="utf-8"))
    document["remotes"][0]["last_success"]["result"] = "interrupted"
    manager.config_path.write_text(
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(HistoryIntegrityError, match="must record a successful result"):
        manager.list_remotes()


@pytest.mark.parametrize("unsafe_form", ["noncanonical", "hardlink", "symlink"])
def test_remote_sidecar_rejects_noncanonical_or_linked_storage(
    tmp_path: Path,
    unsafe_form: str,
):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    manager = _manager(local, remote)
    config = manager.config_path

    if unsafe_form == "noncanonical":
        value = json.loads(config.read_text())
        config.write_text(json.dumps(value, indent=2) + "\n")
    elif unsafe_form == "hardlink":
        os.link(config, tmp_path / "outside-config-link")
    else:
        target = tmp_path / "outside-config"
        config.replace(target)
        config.symlink_to(target)

    with pytest.raises(HistoryIntegrityError):
        manager.list_remotes()


def test_remote_operation_store_is_canonical_durable_and_recovers_interruption(
    tmp_path: Path,
):
    local = _history(tmp_path, "local")
    store = RemoteOperationStore(local)
    completed = store.create(
        run_id="run-remote-history",
        action="fetch",
        remote="origin",
        branch="main",
        prune=True,
        expected_remote_revision=1,
    )
    assert completed["state"] == "queued"
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    raw = store.path.read_bytes()
    assert raw == (
        json.dumps(
            json.loads(raw),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        + "\n"
    ).encode()

    running = store.mark_running(completed["id"])
    assert running["state"] == "running"
    result = RemoteSyncResult(
        operation_id=completed["id"],
        action="fetch",
        remote="origin",
        branches=(
            RemoteBranchStatus(
                remote="origin",
                branch="main",
                local_tip=None,
                remote_tip=None,
                state="absent",
                ahead=0,
                behind=0,
            ),
        ),
        updated_tracking_refs=(),
        pruned_tracking_refs=(),
    )
    succeeded = store.succeed(completed["id"], result)
    assert succeeded["state"] == "succeeded"
    assert succeeded["result"] == remote_result_dict(result)
    assert isinstance(succeeded["result"]["branches"], list)
    assert isinstance(succeeded["result"]["updated_tracking_refs"], list)

    interrupted = store.create(
        run_id="run-remote-history",
        action="pull",
        remote="origin",
        branch="main",
        expected_remote_revision=1,
        expected_local_tip="0" * local.oid_length,
    )
    store.mark_running(interrupted["id"])
    cancelled = store.create(
        run_id="run-other",
        action="fetch",
        remote="backup",
        expected_remote_revision=1,
    )
    cancelled = store.request_cancel(cancelled["id"])
    assert cancelled["state"] == "cancelled"
    assert cancelled["error"]["code"] == "cancelled"

    reopened = RemoteOperationStore(DesignHistoryRepository(local.root))
    assert reopened.recover_interrupted() == 1
    recovered = reopened.get(interrupted["id"])
    assert recovered is not None
    assert recovered["state"] == "failed"
    assert recovered["error"]["code"] == "interrupted"
    assert reopened.get(completed["id"])["state"] == "succeeded"
    assert [item["id"] for item in reopened.list(run_id="run-remote-history")] == [
        interrupted["id"],
        completed["id"],
    ]


def test_remote_operation_store_binds_terminal_result_identity_and_oid_format(
    tmp_path: Path,
):
    local = _history(tmp_path, "local")
    store = RemoteOperationStore(local)
    record = store.create(
        run_id="run-remote-history",
        action="fetch",
        remote="origin",
        branch="main",
        expected_remote_revision=1,
    )
    store.mark_running(record["id"])

    def result(
        *,
        operation_id: str = record["id"],
        action: str = "fetch",
        remote: str = "origin",
        tip: str | None = None,
    ) -> RemoteSyncResult:
        return RemoteSyncResult(
            operation_id=operation_id,
            action=action,
            remote=remote,
            branches=(
                RemoteBranchStatus(
                    remote=remote,
                    branch="main",
                    local_tip=tip,
                    remote_tip=tip,
                    state="up_to_date" if tip is not None else "absent",
                    ahead=0,
                    behind=0,
                ),
            ),
            updated_tracking_refs=(),
            pruned_tracking_refs=(),
        )

    invalid_results = (
        result(operation_id="00000000-0000-0000-0000-000000000000"),
        result(action="push"),
        result(remote="backup"),
        result(tip="0" * (64 if local.oid_length == 40 else 40)),
    )
    for invalid in invalid_results:
        with pytest.raises(HistoryIntegrityError):
            store.succeed(record["id"], invalid)
        assert store.get(record["id"])["state"] == "running"

    assert store.succeed(record["id"], result())["state"] == "succeeded"


def test_remote_operation_store_replays_exact_idempotency_and_rejects_mismatch(
    tmp_path: Path,
):
    local = _history(tmp_path, "local")
    store = RemoteOperationStore(local)
    request = {
        "idempotency_key": "bridge-request-0001",
        "run_id": "run-remote-history",
        "action": "fetch",
        "remote": "origin",
        "branch": "main",
        "prune": False,
        "expected_remote_revision": 1,
    }
    created, replayed = store.create_idempotent(**request)
    assert replayed is False

    reopened = RemoteOperationStore(DesignHistoryRepository(local.root))
    replay, replayed = reopened.create_idempotent(**request)
    assert replayed is True
    assert replay == created

    with pytest.raises(RemoteHistoryError) as mismatch:
        reopened.create_idempotent(**{**request, "prune": True})
    assert mismatch.value.code == "idempotency_conflict"
    assert [item["id"] for item in reopened.list()] == [created["id"]]


def test_remote_operation_store_prunes_terminal_records_to_its_byte_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        remote_history_module,
        "MAX_REMOTE_OPERATIONS_BYTES",
        4096,
    )
    local = _history(tmp_path, "local")
    store = RemoteOperationStore(local)
    operation_ids: list[str] = []
    for index in range(12):
        record = store.create(
            run_id=f"run-byte-budget-{index}",
            action="fetch",
            remote="origin",
            expected_remote_revision=1,
        )
        operation_ids.append(record["id"])
        store.mark_running(record["id"])
        store.succeed(
            record["id"],
            RemoteSyncResult(
                operation_id=record["id"],
                action="fetch",
                remote="origin",
                branches=(),
                updated_tracking_refs=(),
                pruned_tracking_refs=(),
            ),
        )

    assert store.path.stat().st_size <= 4096
    assert store.get(operation_ids[-1]) is not None
    assert store.get(operation_ids[0]) is None
    assert len(store.list(limit=200)) < len(operation_ids)


def test_file_remote_publish_fetch_push_and_safe_pull_both_directions(tmp_path: Path):
    publisher = _history(tmp_path, "publisher")
    hub = _history(tmp_path, "hub")
    consumer = _history(tmp_path, "consumer")
    base = _commit(publisher, expected_tip=None, generation="ver-0000")
    publisher_manager = _manager(publisher, hub)

    assert publisher_manager.status(remote="origin", branch="main").state == "unpublished"
    assert publisher_manager.status(remote="origin", branch="missing").state == "absent"
    publication = publisher_manager.publish(remote="origin", branch="main")
    assert publication.action == "publish"
    assert publication.remote_branch_updated is True
    assert publication.branches[0].state == "up_to_date"
    assert hub.tip("main") == base.oid
    assert publisher.tracking_tip("origin", "main") == base.oid
    assert remote_result_dict(publication)["remote"] == "origin"

    consumer_manager = _manager(consumer, hub)
    fetched = consumer_manager.fetch(remote="origin", branch="main")
    assert fetched.updated_tracking_refs == ("main",)
    assert consumer.tip("main") is None
    assert consumer_manager.status(remote="origin", branch="main").state == "remote_only"
    with pytest.raises(RemoteHistoryError) as stale_create:
        consumer_manager.create_local_branch_from_remote(
            remote="origin",
            remote_branch="main",
            local_branch="main",
            expected_remote_tip="0" * consumer.oid_length,
        )
    assert stale_create.value.code == "stale_lease"
    assert consumer.tip("main") is None
    created = consumer_manager.create_local_branch_from_remote(
        remote="origin",
        remote_branch="main",
        local_branch="main",
        expected_remote_tip=base.oid,
    )
    assert created.tip == base.oid

    publisher_second = _commit(
        publisher,
        expected_tip=base.oid,
        generation="ver-0001",
        width_mm=82.0,
    )
    ahead = publisher_manager.status(remote="origin", branch="main")
    assert (ahead.state, ahead.ahead, ahead.behind) == ("ahead", 1, 0)
    pushed = publisher_manager.push(
        remote="origin",
        branch="main",
        expected_remote_tip=base.oid,
    )
    assert pushed.remote_branch_updated is True
    assert hub.tip("main") == publisher_second.oid

    consumer_manager.fetch(remote="origin", branch="main")
    behind = consumer_manager.status(remote="origin", branch="main")
    assert (behind.state, behind.ahead, behind.behind) == ("behind", 0, 1)
    assert consumer.tip("main") == base.oid
    pulled = consumer_manager.pull(
        remote="origin",
        branch="main",
        expected_local_tip=base.oid,
    )
    assert pulled.local_branch_updated is True
    assert consumer.tip("main") == publisher_second.oid

    consumer_second = _commit(
        consumer,
        expected_tip=publisher_second.oid,
        generation="ver-0002",
        mount_x_mm=14.0,
    )
    consumer_manager.push(
        remote="origin",
        branch="main",
        expected_remote_tip=publisher_second.oid,
    )
    assert hub.tip("main") == consumer_second.oid
    publisher_pull = publisher_manager.pull(
        remote="origin",
        branch="main",
        expected_local_tip=publisher_second.oid,
    )
    assert publisher_pull.local_branch_updated is True
    assert publisher.tip("main") == consumer_second.oid
    assert publisher_manager.status(remote="origin", branch="main").state == "up_to_date"


@pytest.mark.parametrize("prefer_sha256", [False, True], ids=["sha1", "sha256"])
def test_file_remote_round_trip_preserves_explicit_object_format(
    tmp_path: Path,
    prefer_sha256: bool,
):
    local = _history(tmp_path, "local", prefer_sha256=prefer_sha256)
    if prefer_sha256 and local.object_format != "sha256":
        pytest.skip("host Git does not support SHA-256 repositories")
    remote = _history(tmp_path, "remote", prefer_sha256=prefer_sha256)
    consumer = _history(tmp_path, "consumer", prefer_sha256=prefer_sha256)
    tip = _commit(local, expected_tip=None, generation="ver-0000")

    _manager(local, remote).publish(remote="origin", branch="main")
    consumer_manager = _manager(consumer, remote)
    consumer_manager.fetch(remote="origin", branch="main")

    expected_format = "sha256" if prefer_sha256 else "sha1"
    expected_length = 64 if prefer_sha256 else 40
    assert {local.object_format, remote.object_format, consumer.object_format} == {
        expected_format
    }
    assert len(tip.oid) == expected_length
    assert consumer.tracking_tip("origin", "main") == tip.oid


@pytest.mark.parametrize(
    ("local_sha256", "remote_sha256"),
    [(False, True), (True, False)],
    ids=["sha1-receives-sha256", "sha256-receives-sha1"],
)
def test_file_remote_rejects_object_format_mismatch_in_both_directions(
    tmp_path: Path,
    local_sha256: bool,
    remote_sha256: bool,
):
    local = _history(tmp_path, "local", prefer_sha256=local_sha256)
    remote = _history(tmp_path, "remote", prefer_sha256=remote_sha256)
    if local.object_format == remote.object_format:
        pytest.skip("host Git does not expose both SHA-1 and SHA-256 repositories")
    _commit(remote, expected_tip=None, generation="ver-0000")
    manager = _manager(local, remote)

    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin", branch="main")

    assert raised.value.code == "object_format_mismatch"
    assert local.tracking_tip("origin", "main") is None


def test_divergence_preserves_local_tip_and_exposes_semantic_compare_and_preview(
    tmp_path: Path,
):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    base = _commit(local, expected_tip=None, generation="ver-0000")
    manager = _manager(local, remote)
    manager.publish(remote="origin", branch="main")
    local_tip = _commit(
        local,
        expected_tip=base.oid,
        generation="ver-local",
        width_mm=82.0,
    )
    remote_tip = _commit(
        remote,
        expected_tip=base.oid,
        generation="ver-remote",
        width_mm=86.0,
    )

    manager.fetch(remote="origin", branch="main")
    status = manager.status(remote="origin", branch="main")
    assert (status.state, status.ahead, status.behind) == ("diverged", 1, 1)
    tips_before = (local.tip("main"), local.tracking_tip("origin", "main"))
    comparison = manager.compare_remote(
        local_branch="main",
        remote="origin",
        remote_branch="main",
    )
    preview = manager.preview_remote_merge(
        local_branch="main",
        remote="origin",
        remote_branch="main",
    )
    assert comparison["base_oid"] == local_tip.oid
    assert comparison["head_oid"] == remote_tip.oid
    assert comparison["merge_bases"] == [base.oid]
    assert comparison["authored_state_changed"] is True
    assert preview.ours_oid == local_tip.oid
    assert preview.theirs_oid == remote_tip.oid
    assert preview.clean is False
    assert any(conflict.entity_id == "spec-enclosure-shell" for conflict in preview.conflicts)
    assert (local.tip("main"), local.tracking_tip("origin", "main")) == tips_before

    with pytest.raises(RemoteHistoryError) as pull_error:
        manager.pull(
            remote="origin",
            branch="main",
            expected_local_tip=local_tip.oid,
        )
    assert pull_error.value.code == "diverged"
    assert local.tip("main") == local_tip.oid
    assert remote.tip("main") == remote_tip.oid


def test_push_with_stale_lease_never_rewinds_remote(tmp_path: Path):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    base = _commit(local, expected_tip=None, generation="ver-0000")
    manager = _manager(local, remote)
    manager.publish(remote="origin", branch="main")
    local_tip = _commit(
        local,
        expected_tip=base.oid,
        generation="ver-local",
        width_mm=82.0,
    )
    remote_tip = _commit(
        remote,
        expected_tip=base.oid,
        generation="ver-remote",
        mount_x_mm=16.0,
    )

    with pytest.raises(RemoteHistoryError) as raised:
        manager.push(
            remote="origin",
            branch="main",
            expected_remote_tip=base.oid,
        )

    assert raised.value.code == "stale_lease"
    assert raised.value.details["actual_tip"] == remote_tip.oid
    assert remote.tip("main") == remote_tip.oid
    assert local.tip("main") == local_tip.oid


def test_remote_only_branch_requires_explicit_creation_and_exact_tracking_tip(
    tmp_path: Path,
):
    remote = _history(tmp_path, "remote")
    local = _history(tmp_path, "local")
    tip = _commit(remote, branch="concept/a", expected_tip=None, generation="ver-0000")
    manager = _manager(local, remote)
    manager.fetch(remote="origin", branch="concept/a")

    status = manager.status(remote="origin", branch="concept/a")
    assert status.state == "remote_only"
    assert local.tip("concept/a") is None
    with pytest.raises(RemoteHistoryError) as stale:
        manager.create_local_branch_from_remote(
            remote="origin",
            remote_branch="concept/a",
            local_branch="work/a",
            expected_remote_tip="0" * local.oid_length,
        )
    assert stale.value.code == "stale_lease"
    assert local.tip("work/a") is None

    created = manager.create_local_branch_from_remote(
        remote="origin",
        remote_branch="concept/a",
        local_branch="work/a",
        expected_remote_tip=tip.oid,
    )
    assert created.tip == tip.oid
    assert local.tip("concept/a") is None
    assert local.tip("work/a") == tip.oid


def test_fetch_prune_and_remote_removal_never_delete_local_design_branch(tmp_path: Path):
    remote = _history(tmp_path, "remote")
    local = _history(tmp_path, "local")
    remote_tip = _commit(remote, expected_tip=None, generation="ver-0000")
    manager = _manager(local, remote)
    manager.fetch(remote="origin", branch="main")
    manager.create_local_branch_from_remote(
        remote="origin",
        remote_branch="main",
        local_branch="main",
        expected_remote_tip=remote_tip.oid,
    )
    remote._run(
        ["update-ref", "-d", "refs/heads/design/main", remote_tip.oid],
        write=True,
    )

    pruned = manager.fetch(remote="origin", prune=True)
    assert pruned.pruned_tracking_refs == ("main",)
    assert local.tracking_tip("origin", "main") is None
    assert local.tip("main") == remote_tip.oid
    manager.remove_remote(name="origin", expected_revision=1)
    assert local.tip("main") == remote_tip.oid


def test_full_ref_replacement_persists_bounded_update_and_prune_churn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(history_module, "MAX_REFS", 2)
    monkeypatch.setattr(remote_history_module, "MAX_REFS", 2)
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    old_tips = {
        branch: _commit(
            remote,
            branch=branch,
            expected_tip=None,
            generation=f"ver-{branch}",
        ).oid
        for branch in ("old-a", "old-b")
    }
    manager = _manager(local, remote)
    manager.fetch(remote="origin")
    for branch, tip in old_tips.items():
        remote._run(
            ["update-ref", "-d", f"refs/heads/design/{branch}", tip],
            write=True,
        )
    for branch in ("new-a", "new-b"):
        _commit(
            remote,
            branch=branch,
            expected_tip=None,
            generation=f"ver-{branch}",
        )

    result = manager.fetch(remote="origin", prune=True)

    assert result.updated_tracking_refs == ("new-a", "new-b")
    assert result.pruned_tracking_refs == ("old-a", "old-b")
    assert len(result.branches) == 4
    assert manager.list_remotes()[0].last_success["branch_count"] == 4
    store = RemoteOperationStore(local)
    record = store.create(
        run_id="run-churn",
        action="fetch",
        remote="origin",
        expected_remote_revision=1,
    )
    store.mark_running(record["id"])
    persisted = store.succeed(
        record["id"],
        RemoteSyncResult(
            operation_id=record["id"],
            action="fetch",
            remote="origin",
            branches=result.branches,
            updated_tracking_refs=result.updated_tracking_refs,
            pruned_tracking_refs=result.pruned_tracking_refs,
        ),
    )
    assert persisted["state"] == "succeeded"
    assert len(persisted["result"]["branches"]) == 4


REMOTE_POISONS = (
    "unexpected-ref",
    "config",
    "hook",
    "symlink",
    "hardlink",
    "alternates",
    "replace",
    "graft",
    "shallow",
    "symbolic-ref",
)


def _poison_remote(
    remote: DesignHistoryRepository,
    *,
    kind: str,
    tip: str,
    tmp_path: Path,
) -> None:
    if kind == "unexpected-ref":
        remote._run(
            ["update-ref", "refs/heads/not-design", tip],
            write=True,
        )
    elif kind == "config":
        with (remote.git_dir / "config").open("a", encoding="utf-8") as stream:
            stream.write("\n[remote \"hostile\"]\n\turl = file:///tmp/ignored\n")
    elif kind == "hook":
        hook = remote.git_dir / "hooks" / "pre-upload-pack"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
    elif kind == "symlink":
        outside = tmp_path / "outside-hook"
        outside.write_text("not a hook\n")
        hook = remote.git_dir / "hooks" / "outside.sample"
        hook.parent.mkdir(exist_ok=True)
        hook.symlink_to(outside)
    elif kind == "hardlink":
        hook = remote.git_dir / "hooks" / "linked.sample"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("not executable\n")
        os.link(hook, tmp_path / "outside-hardlink")
    elif kind == "alternates":
        (remote.git_dir / "objects" / "info" / "alternates").write_text(
            "/tmp/hostile-objects\n"
        )
    elif kind == "replace":
        (remote.git_dir / "refs" / "replace").mkdir(parents=True)
    elif kind == "graft":
        graft = remote.git_dir / "info" / "grafts"
        graft.parent.mkdir(exist_ok=True)
        graft.write_text(f"{tip}\n")
    elif kind == "shallow":
        (remote.git_dir / "shallow").write_text(f"{tip}\n")
    elif kind == "symbolic-ref":
        symbolic = remote.git_dir / "refs" / "heads" / "design" / "alias"
        symbolic.parent.mkdir(parents=True, exist_ok=True)
        symbolic.write_text("ref: refs/heads/design/main\n")
    else:  # pragma: no cover - test table and helper must stay in lockstep
        raise AssertionError(kind)


@pytest.mark.parametrize("kind", REMOTE_POISONS)
def test_file_remote_rejects_hostile_refs_config_hooks_and_indirection(
    tmp_path: Path,
    kind: str,
):
    remote = _history(tmp_path, "remote")
    local = _history(tmp_path, "local")
    tip = _commit(remote, expected_tip=None, generation="ver-0000")
    manager = _manager(local, remote)
    _poison_remote(remote, kind=kind, tip=tip.oid, tmp_path=tmp_path)

    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin")

    assert raised.value.code == "hostile_or_corrupt_remote"
    assert local.tracking_tip("origin", "main") is None
    assert local.tip("main") is None


def test_file_remote_path_with_symlink_component_is_rejected(tmp_path: Path):
    remote = _history(tmp_path, "remote")
    local = _history(tmp_path, "local")
    _commit(remote, expected_tip=None, generation="ver-0000")
    alias = tmp_path / "remote-alias"
    alias.symlink_to(remote.root, target_is_directory=True)
    manager = RemoteHistoryManager(local)
    manager.configure_remote(
        name="origin",
        url=(alias / "repository.git").as_uri(),
        expected_revision=None,
    )

    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin")

    assert raised.value.code == "hostile_or_corrupt_remote"
    assert local.tracking_tip("origin", "main") is None


def test_intermediate_remote_tracking_parent_symlink_is_rejected(tmp_path: Path):
    local = _history(tmp_path, "local")
    outside = tmp_path / "outside-tracking"
    outside.mkdir()
    remotes_parent = local.git_dir / "refs" / "remotes"
    assert not remotes_parent.exists()
    remotes_parent.symlink_to(outside, target_is_directory=True)

    with pytest.raises(HistoryIntegrityError):
        local.verify_integrity()


def test_wrong_project_and_structurally_invalid_commit_are_distinct_failures(
    tmp_path: Path,
):
    local = _history(tmp_path, "local")
    wrong_project = _history(
        tmp_path,
        "wrong-project",
        project_id="prj-another-project",
    )
    wrong_manager = _manager(local, wrong_project, name="wrong")
    with pytest.raises(RemoteHistoryError) as wrong:
        wrong_manager.fetch(remote="wrong")
    assert wrong.value.code == "project_mismatch"

    invalid_remote = _history(tmp_path, "invalid-remote")
    invalid = _empty_invalid_commit(invalid_remote)
    invalid_remote._run(
        ["update-ref", "refs/heads/design/main", invalid],
        write=True,
    )
    invalid_manager = _manager(local, invalid_remote, name="invalid")
    with pytest.raises(RemoteHistoryError) as corrupt:
        invalid_manager.fetch(remote="invalid", branch="main")
    assert corrupt.value.code == "verification_failed"
    assert local.tracking_tip("invalid", "main") is None


def test_physically_corrupt_remote_object_is_not_admitted(tmp_path: Path):
    remote = _history(tmp_path, "remote")
    local = _history(tmp_path, "local")
    tip = _commit(remote, expected_tip=None, generation="ver-0000")
    manager = _manager(local, remote)
    loose_commit = remote.git_dir / "objects" / tip.oid[:2] / tip.oid[2:]
    assert loose_commit.is_file()
    loose_commit.chmod(0o600)
    loose_commit.write_bytes(b"corrupt-object")

    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin", branch="main")

    assert raised.value.code == "hostile_or_corrupt_remote"
    assert local.tracking_tip("origin", "main") is None


@pytest.mark.parametrize(
    ("scheme", "expected_code"),
    [
        ("https", "authentication_required"),
        ("ssh", "capability_unavailable"),
    ],
)
def test_unavailable_network_capabilities_fail_before_git_or_prompting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scheme: str,
    expected_code: str,
):
    local = _history(tmp_path, "local")
    manager = RemoteHistoryManager(local)
    manager.configure_remote(
        name="origin",
        url=f"{scheme}://example.com/team/repository.git",
        expected_revision=None,
    )

    def unexpected_git(*args: object, **kwargs: object) -> object:
        raise AssertionError("Git must not run for an unavailable capability")

    monkeypatch.setattr(manager, "_run_git", unexpected_git)
    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin")
    assert raised.value.code == expected_code


def test_git_child_environment_is_an_allowlist_without_credentials_or_shell_hooks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    local = _history(tmp_path, "local")
    manager = RemoteHistoryManager(local)
    secrets = {
        "HOME": str(tmp_path / "secret-home"),
        "GIT_CONFIG_PARAMETERS": "url.secret.insteadOf=file://",
        "GIT_SSH_COMMAND": "sh -c hostile",
        "SSH_AUTH_SOCK": str(tmp_path / "agent.sock"),
        "HTTPS_PROXY": "https://user:password@proxy.invalid",
        "GIT_ASKPASS": str(tmp_path / "askpass"),
        "GITHUB_TOKEN": "secret-token",
    }
    for key, value in secrets.items():
        monkeypatch.setenv(key, value)

    environment = manager._git_environment(transport="file")

    assert not ((set(secrets) - {"GIT_ASKPASS"}) & set(environment))
    assert environment["GIT_ASKPASS"] != secrets["GIT_ASKPASS"]
    assert environment["GIT_ASKPASS"].endswith("/false")
    assert environment["GIT_CONFIG_NOSYSTEM"] == "1"
    assert environment["GIT_CONFIG_GLOBAL"] == os.devnull
    assert environment["GIT_TERMINAL_PROMPT"] == "0"
    assert environment["GIT_NO_REPLACE_OBJECTS"] == "1"
    assert environment["GIT_ALLOW_PROTOCOL"] == "file"
    assert all("secret" not in value for value in environment.values())


def test_git_failure_mapping_never_exposes_raw_diagnostics():
    secret = "https://user:password@example.com/private/repository.git"
    raw = GitCommandError("fetch", 128, f"authentication failed for {secret}")

    public = RemoteHistoryManager._map_git_failure(raw, action="fetch")

    assert public.code == "authentication_required"
    assert secret not in str(public)
    assert secret not in json.dumps(public.as_dict())


@pytest.mark.parametrize("mode", ["timeout", "cancelled"])
def test_process_supervisor_enforces_deadline_and_cancellation(
    tmp_path: Path,
    mode: str,
):
    local = _history(tmp_path, "local")
    manager = RemoteHistoryManager(local, timeout_seconds=1.0)
    sleeper = tmp_path / "fake-git"
    sleeper.write_text("#!/bin/sh\nsleep 30\n")
    sleeper.chmod(0o700)
    local.git_path = str(sleeper)
    cancel_event = threading.Event()
    timer: threading.Timer | None = None
    if mode == "cancelled":
        timer = threading.Timer(0.05, cancel_event.set)
        timer.start()
        deadline = time.monotonic() + 5.0
    else:
        deadline = time.monotonic() + 0.1

    started = time.monotonic()
    try:
        with pytest.raises(RemoteHistoryError) as raised:
            manager._run_git(
                local.git_dir,
                ["version"],
                transport="file",
                deadline=deadline,
                cancel_event=cancel_event,
            )
    finally:
        if timer is not None:
            timer.cancel()
    elapsed = time.monotonic() - started

    assert raised.value.code == mode
    assert elapsed < 2.0


def test_public_fetch_honors_preexisting_cancellation_without_mutation(tmp_path: Path):
    remote = _history(tmp_path, "remote")
    local = _history(tmp_path, "local")
    _commit(remote, expected_tip=None, generation="ver-0000")
    manager = _manager(local, remote)
    cancelled = threading.Event()
    cancelled.set()

    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin", cancel_event=cancelled)

    assert raised.value.code == "cancelled"
    assert local.tracking_tip("origin", "main") is None


def test_storage_scan_checks_cancellation_between_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    local = _history(tmp_path, "local")
    manager = RemoteHistoryManager(local)
    cancel = threading.Event()
    original_check = manager._check_cancel
    checks = 0

    def cancel_during_scan(event: threading.Event | None) -> None:
        nonlocal checks
        checks += 1
        if checks == 5:
            cancel.set()
        original_check(event)

    monkeypatch.setattr(manager, "_check_cancel", cancel_during_scan)
    with pytest.raises(RemoteHistoryError) as raised:
        manager._directory_size(
            local.git_dir,
            deadline=time.monotonic() + 5.0,
            cancel_event=cancel,
        )

    assert checks >= 5
    assert raised.value.code == "cancelled"


def test_next_operation_reaps_validated_crash_staging_before_fetch(tmp_path: Path):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    remote_tip = _commit(remote, expected_tip=None, generation="ver-remote")
    manager = _manager(local, remote)
    staging_parent = local.root / ".remote-staging"
    staging_parent.mkdir(mode=0o700)
    crashed = staging_parent / "operation-crashed"
    crashed.mkdir(mode=0o700)
    stale = crashed / "history"
    stale.mkdir(mode=0o700)
    (stale / "partial-pack").write_bytes(b"interrupted")

    result = manager.fetch(remote="origin", branch="main")

    assert result.branches[0].remote_tip == remote_tip.oid
    assert not (local.root / ".remote-staging" / "operation-crashed").exists()


@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
def test_command_output_cap_terminates_git_and_returns_bounded_error(tmp_path: Path):
    local = _history(tmp_path, "local")
    manager = RemoteHistoryManager(local)
    blob = local._run(
        ["hash-object", "-w", "--stdin"],
        write=True,
        input_bytes=b"x" * 4096,
    ).strip()

    with pytest.raises(RemoteHistoryError) as raised:
        manager._run_git(
            local.git_dir,
            ["cat-file", "blob", blob],
            transport="file",
            deadline=time.monotonic() + 5.0,
            cancel_event=None,
            max_output=64,
        )

    assert raised.value.code == "oversized_transfer"
    assert len(str(raised.value)) <= 240


def test_transfer_cap_rejects_large_reachable_history_before_tracking_publication(
    tmp_path: Path,
):
    remote = _history(tmp_path, "remote")
    local = _history(tmp_path, "local")
    incompressible = "".join(
        hashlib.sha256(str(index).encode()).hexdigest() for index in range(4096)
    )
    _commit(
        remote,
        expected_tip=None,
        generation="ver-0000",
        description=incompressible,
    )
    manager = _manager(
        local,
        remote,
        max_transfer_bytes=64 * 1024,
    )

    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin", branch="main")

    assert raised.value.code == "oversized_transfer"
    assert local.tracking_tip("origin", "main") is None


def test_aggregate_remote_object_quota_rejects_promotion_before_ref_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        remote_history_module,
        "MAX_REMOTE_OBJECT_STORAGE_BYTES",
        1,
    )
    remote = _history(tmp_path, "remote")
    local = _history(tmp_path, "local")
    _commit(remote, expected_tip=None, generation="ver-remote")
    manager = _manager(local, remote)

    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin", branch="main")

    assert raised.value.code == "oversized_transfer"
    assert local.tracking_tip("origin", "main") is None


def test_publication_preflights_the_complete_reachable_pack_budget(tmp_path: Path):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    incompressible = "".join(
        hashlib.sha256(str(index).encode()).hexdigest() for index in range(4096)
    )
    local_tip = _commit(
        local,
        expected_tip=None,
        generation="ver-oversized-publication",
        description=incompressible,
    )
    manager = _manager(
        local,
        remote,
        max_transfer_bytes=64 * 1024,
    )

    with pytest.raises(RemoteHistoryError) as raised:
        manager.publish(
            remote="origin",
            branch="main",
            expected_local_tip=local_tip.oid,
            expected_remote_revision=1,
        )

    assert raised.value.code == "oversized_transfer"
    assert remote.tip("main") is None
    assert local.tracking_tip("origin", "main") is None


def test_fetch_rejects_combined_graph_overflow_before_tracking_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(history_module, "MAX_LOG_COMMITS", 2)
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    local_first = _commit(local, expected_tip=None, generation="ver-local-0000")
    local_tip = _commit(
        local,
        expected_tip=local_first.oid,
        generation="ver-local-0001",
        width_mm=81.0,
    )
    remote_first = _commit(remote, expected_tip=None, generation="ver-remote-0000")
    _commit(
        remote,
        expected_tip=remote_first.oid,
        generation="ver-remote-0001",
        width_mm=91.0,
    )
    manager = _manager(local, remote)

    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin", branch="main")

    assert raised.value.code == "verification_failed"
    assert local.tip("main") == local_tip.oid
    assert local.tracking_tip("origin", "main") is None


def test_file_publication_rejects_destination_combined_graph_overflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(history_module, "MAX_LOG_COMMITS", 2)
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    local_first = _commit(local, expected_tip=None, generation="ver-local-0000")
    local_tip = _commit(
        local,
        expected_tip=local_first.oid,
        generation="ver-local-0001",
        width_mm=81.0,
    )
    remote_first = _commit(
        remote,
        branch="other",
        expected_tip=None,
        generation="ver-remote-0000",
    )
    remote_tip = _commit(
        remote,
        branch="other",
        expected_tip=remote_first.oid,
        generation="ver-remote-0001",
        width_mm=91.0,
    )
    manager = _manager(local, remote)

    with pytest.raises(RemoteHistoryError) as raised:
        manager.publish(
            remote="origin",
            branch="main",
            expected_local_tip=local_tip.oid,
            expected_remote_revision=1,
        )

    assert raised.value.code == "verification_failed"
    assert remote.tip("main") is None
    assert remote.tip("other") == remote_tip.oid


def test_file_publication_rejects_destination_ref_limit_overflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(history_module, "MAX_REFS", 1)
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    local_tip = _commit(local, expected_tip=None, generation="ver-local")
    remote_tip = _commit(
        remote,
        branch="other",
        expected_tip=None,
        generation="ver-remote",
    )
    manager = _manager(local, remote)

    with pytest.raises(RemoteHistoryError) as raised:
        manager.publish(
            remote="origin",
            branch="main",
            expected_local_tip=local_tip.oid,
            expected_remote_revision=1,
        )

    assert raised.value.code == "verification_failed"
    assert remote.tip("main") is None
    assert remote.tip("other") == remote_tip.oid


@pytest.mark.parametrize(
    ("fault_stage", "published_before_retry"),
    [
        ("after_object_promotion", False),
        ("after_tracking_publication", True),
    ],
)
def test_fetch_fault_after_object_or_ref_publication_is_safely_retryable(
    tmp_path: Path,
    fault_stage: str,
    published_before_retry: bool,
):
    remote = _history(tmp_path, "remote")
    local = _history(tmp_path, "local")
    tip = _commit(remote, expected_tip=None, generation="ver-0000")

    def inject(stage: str) -> None:
        if stage == fault_stage:
            raise RemoteHistoryError("interrupted", "injected synchronization fault")

    manager = _manager(local, remote, fault_injector=inject)
    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin", branch="main")
    assert raised.value.code == "interrupted"
    assert local.tracking_tip("origin", "main") == (
        tip.oid if published_before_retry else None
    )
    if fault_stage == "after_object_promotion":
        assert local.checkout_oid(tip.oid).oid == tip.oid
    failed_configuration = manager.list_remotes()[0]
    assert failed_configuration.last_attempt is not None
    assert failed_configuration.last_attempt["result"] == "interrupted"
    assert failed_configuration.last_success is None

    retry = RemoteHistoryManager(local)
    result = retry.fetch(remote="origin", branch="main")
    assert result.branches[0].state == "remote_only"
    assert local.tracking_tip("origin", "main") == tip.oid
    assert retry.list_remotes()[0].last_success["result"] == "succeeded"


def test_timeout_after_remote_accepts_push_reconciles_and_publishes_tracking_tip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    base = _commit(local, expected_tip=None, generation="ver-0000")
    initial = _manager(local, remote)
    initial.publish(remote="origin", branch="main")
    local_tip = _commit(
        local,
        expected_tip=base.oid,
        generation="ver-0001",
        width_mm=84.0,
    )
    # Leave enough budget for the full destination-wide staging projection;
    # the injected post-push sleep still consumes the exact remaining deadline.
    manager = RemoteHistoryManager(local, timeout_seconds=10.0)
    original_run = manager._run_git

    def timeout_after_push(
        git_dir: Path,
        arguments: object,
        **kwargs: object,
    ) -> object:
        value = original_run(
            git_dir,
            arguments,  # type: ignore[arg-type]
            **kwargs,  # type: ignore[arg-type]
        )
        if arguments[0] == "push":  # type: ignore[index]
            deadline = kwargs["deadline"]
            assert isinstance(deadline, float)
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(remaining + 0.025)
            raise RemoteHistoryError("timeout", "injected timeout after remote acceptance")
        return value

    monkeypatch.setattr(manager, "_run_git", timeout_after_push)
    result = manager.push(
        remote="origin",
        branch="main",
        expected_remote_tip=base.oid,
    )

    assert result.reconciled_after_interrupt is True
    assert result.remote_branch_updated is True
    assert remote.tip("main") == local_tip.oid
    assert local.tracking_tip("origin", "main") == local_tip.oid
    assert result.branches[0].state == "up_to_date"


def test_pull_reports_cas_conflict_when_local_tip_moves_during_fetch(tmp_path: Path):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    base = _commit(local, expected_tip=None, generation="ver-0000")
    initial = _manager(local, remote)
    initial.publish(remote="origin", branch="main")
    remote_tip = _commit(
        remote,
        expected_tip=base.oid,
        generation="ver-remote",
        width_mm=84.0,
    )
    raced = False

    def race_local_tip(stage: str) -> None:
        nonlocal raced
        if stage != "after_tracking_publication" or raced:
            return
        raced = True
        local._update_branch_cas(
            "main",
            new_oid=remote_tip.oid,
            expected_oid=base.oid,
            reason="concurrent local winner",
        )

    manager = RemoteHistoryManager(local, fault_injector=race_local_tip)
    with pytest.raises(RemoteHistoryError) as raised:
        manager.pull(
            remote="origin",
            branch="main",
            expected_local_tip=base.oid,
        )

    assert raced is True
    assert raised.value.code == "operation_conflict"
    assert local.tip("main") == remote_tip.oid
    assert local.tracking_tip("origin", "main") == remote_tip.oid
    assert remote.tip("main") == remote_tip.oid


def test_tracking_ref_compare_and_swap_loser_cannot_overwrite_concurrent_winner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    base = _commit(local, expected_tip=None, generation="ver-0000")
    manager = _manager(local, remote)
    manager.publish(remote="origin", branch="main")
    local.create_branch("competing", from_oid=base.oid)
    competing = _commit(
        local,
        branch="competing",
        expected_tip=base.oid,
        generation="ver-competing",
        width_mm=92.0,
    )
    remote_tip = _commit(
        remote,
        expected_tip=base.oid,
        generation="ver-remote",
        width_mm=84.0,
    )
    original_update = local.update_tracking_refs
    raced = False

    def update_with_winner(
        remote_name: str,
        *,
        updates: object,
        reason: str,
        _deadline: float | None = None,
    ) -> None:
        nonlocal raced
        if not raced:
            raced = True
            original_update(
                "origin",
                updates={"main": (competing.oid, base.oid)},
                reason="concurrent tracking winner",
                _deadline=_deadline,
            )
        original_update(
            remote_name,
            updates=updates,  # type: ignore[arg-type]
            reason=reason,
            _deadline=_deadline,
        )

    monkeypatch.setattr(local, "update_tracking_refs", update_with_winner)
    with pytest.raises(RemoteHistoryError) as raised:
        manager.fetch(remote="origin", branch="main")

    assert raised.value.code == "operation_conflict"
    assert local.tracking_tip("origin", "main") == competing.oid
    assert local.tip("main") == base.oid
    assert remote.tip("main") == remote_tip.oid
    assert local.checkout_oid(remote_tip.oid).oid == remote_tip.oid


def test_concurrent_configuration_compare_and_swap_has_exactly_one_winner(
    tmp_path: Path,
):
    local = _history(tmp_path, "local")
    initial_remote = _history(tmp_path, "initial-remote")
    candidates = [
        _history(tmp_path, "candidate-one"),
        _history(tmp_path, "candidate-two"),
    ]
    RemoteHistoryManager(local).configure_remote(
        name="origin",
        url=initial_remote.git_dir.as_uri(),
        expected_revision=None,
    )
    barrier = threading.Barrier(3)
    successes: list[str] = []
    failures: list[RemoteHistoryError] = []

    def configure(candidate: DesignHistoryRepository) -> None:
        manager = RemoteHistoryManager(local)
        barrier.wait()
        try:
            result = manager.configure_remote(
                name="origin",
                url=candidate.git_dir.as_uri(),
                expected_revision=1,
            )
        except RemoteHistoryError as exc:
            failures.append(exc)
        else:
            successes.append(result.display_url)

    threads = [threading.Thread(target=configure, args=(candidate,)) for candidate in candidates]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join(timeout=5.0)

    assert all(not thread.is_alive() for thread in threads)
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].code == "operation_conflict"
    assert failures[0].details["actual_revision"] == 2
    assert RemoteHistoryManager(local).list_remotes()[0].revision == 2


def test_queued_operation_revision_cannot_be_redirected_to_a_reconfigured_remote(
    tmp_path: Path,
):
    local = _history(tmp_path, "local")
    first_remote = _history(tmp_path, "first-remote")
    second_remote = _history(tmp_path, "second-remote")
    tip = _commit(local, expected_tip=None, generation="ver-queued-publication")
    manager = _manager(local, first_remote)
    configured = manager.configure_remote(
        name="origin",
        url=second_remote.git_dir.as_uri(),
        expected_revision=1,
    )
    assert configured.revision == 2

    with pytest.raises(RemoteHistoryError) as raised:
        manager.publish(
            remote="origin",
            branch="main",
            expected_local_tip=tip.oid,
            expected_remote_revision=1,
        )

    assert raised.value.code == "operation_conflict"
    assert raised.value.details == {
        "remote": "origin",
        "expected_revision": 1,
        "actual_revision": 2,
    }
    assert first_remote.tip("main") is None
    assert second_remote.tip("main") is None


def test_local_and_file_remote_hooks_are_never_executed(tmp_path: Path):
    local = _history(tmp_path, "local")
    remote = _history(tmp_path, "remote")
    _commit(local, expected_tip=None, generation="ver-0000")
    local_marker = tmp_path / "local-hook-ran"
    local_hook = local.git_dir / "hooks" / "pre-push"
    local_hook.parent.mkdir(exist_ok=True)
    local_hook.write_text(
        f"#!/bin/sh\nprintf executed > {shlex.quote(str(local_marker))}\n"
    )
    local_hook.chmod(0o700)
    manager = _manager(local, remote)

    manager.publish(remote="origin", branch="main")

    assert not local_marker.exists()

    hostile_remote = _history(tmp_path, "hostile-remote")
    _commit(hostile_remote, expected_tip=None, generation="ver-0001")
    remote_marker = tmp_path / "remote-hook-ran"
    remote_hook = hostile_remote.git_dir / "hooks" / "pre-receive"
    remote_hook.parent.mkdir(exist_ok=True)
    remote_hook.write_text(
        f"#!/bin/sh\nprintf executed > {shlex.quote(str(remote_marker))}\n"
    )
    remote_hook.chmod(0o700)
    hostile_manager = _manager(local, hostile_remote, name="hostile")
    with pytest.raises(RemoteHistoryError) as raised:
        hostile_manager.fetch(remote="hostile")
    assert raised.value.code == "hostile_or_corrupt_remote"
    assert not remote_marker.exists()


def test_fetch_does_not_touch_source_repository_ambient_git_or_artifact_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    remote = _history(tmp_path, "remote")
    local = _history(tmp_path, "local")
    artifact_bytes = b"external-step-bytes"
    artifact_path = tmp_path / "remote-artifacts" / "enclosure.step"
    artifact_path.parent.mkdir()
    artifact_path.write_bytes(artifact_bytes)
    tip = _commit(
        remote,
        expected_tip=None,
        generation="ver-0000",
        include_artifact=True,
    )
    manager = _manager(local, remote)
    remote_before = _repository_fingerprint(remote.root)
    ambient = tmp_path / "ambient-source"
    ambient_git = ambient / ".git"
    ambient_git.mkdir(parents=True)
    ambient_sentinel = ambient_git / "SOURCE_REPOSITORY_SENTINEL"
    ambient_sentinel.write_bytes(b"must remain untouched")
    monkeypatch.chdir(ambient)

    manager.fetch(remote="origin", branch="main")

    assert remote.tip("main") == tip.oid
    assert _repository_fingerprint(remote.root) == remote_before
    assert ambient_sentinel.read_bytes() == b"must remain untouched"
    assert artifact_path.read_bytes() == artifact_bytes
    assert not (local.root / "artifacts" / "enclosure.step").exists()
    for path in local.root.rglob("*"):
        if path.is_file():
            assert artifact_bytes not in path.read_bytes()
    snapshot = local.checkout_oid(tip.oid)
    pointers = snapshot.manifest["artifact_pointers"]
    assert pointers[0]["sha256"] == ARTIFACT_DIGEST
    assert pointers[0]["size_bytes"] == len(b"external-step-bytes")
