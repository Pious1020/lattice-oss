"""Transactional, replayable artifact publication for CAD-domain handlers."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Any

from .contracts import (
    DOMAIN_PROVIDER_ID,
    ArtifactRecord,
    DomainExecutionError,
    canonical_json,
    sha256_file,
)

_SAFE_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,79}$")
_MEDIA_TYPES = {
    ".3mf": "model/3mf",
    ".csv": "text/csv",
    ".dxf": "image/vnd.dxf",
    ".iges": "model/iges",
    ".igs": "model/iges",
    ".json": "application/json",
    ".pdf": "application/pdf",
    ".step": "model/step",
    ".stl": "model/stl",
    ".svg": "image/svg+xml",
    ".txt": "text/plain",
    ".zip": "application/zip",
}


class DomainWorkspace:
    """Private staging directory committed to an immutable state-hash path."""

    def __init__(
        self,
        root: str | Path,
        *,
        generation: str,
        tool_id: str,
        authored_state_sha256: str,
    ) -> None:
        self.root = Path(root).expanduser()
        if not self.root.is_absolute():
            raise DomainExecutionError("workspace_root", "artifact root must be absolute")
        self._prepare_root()
        self.generation = generation
        self.tool_id = tool_id
        self.authored_state_sha256 = authored_state_sha256
        tool_slug = tool_id.replace(".", "-").replace("_", "-")
        self.target = self.root / generation / tool_slug / authored_state_sha256
        self._verify_target_ancestry()
        parent = self.target.parent
        parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.staging = Path(tempfile.mkdtemp(prefix=".cad-domain-", dir=parent))
        os.chmod(self.staging, 0o700)
        self._files: list[tuple[str, str, Path]] = []
        self._committed = False

    def _prepare_root(self) -> None:
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        root_stat = os.lstat(self.root)
        if not stat.S_ISDIR(root_stat.st_mode) or stat.S_ISLNK(root_stat.st_mode):
            raise DomainExecutionError("workspace_root", "artifact root must be a real directory")
        if root_stat.st_uid != os.geteuid():
            raise DomainExecutionError("workspace_owner", "artifact root has the wrong owner")
        if root_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise DomainExecutionError("workspace_mode", "artifact root must be owner-only")

    def _verify_target_ancestry(self) -> None:
        try:
            self.target.relative_to(self.root)
        except ValueError as exc:
            raise DomainExecutionError("workspace_escape", "artifact target escaped root") from exc
        current = self.root
        for part in self.target.relative_to(self.root).parts:
            current = current / part
            if current.exists() and current.is_symlink():
                raise DomainExecutionError(
                    "workspace_symlink", "artifact ancestry contains a symlink"
                )

    @property
    def replay_available(self) -> bool:
        return self.target.is_dir() and not self.target.is_symlink()

    def path(self, name: str) -> Path:
        if Path(name).name != name or not name or name.startswith("."):
            raise DomainExecutionError("artifact_name", "artifact filename is invalid")
        path = self.staging / name
        if path.parent != self.staging:
            raise DomainExecutionError("artifact_name", "artifact filename escaped staging")
        return path

    def add_file(self, name: str, artifact_type: str, *, media_type: str | None = None) -> Path:
        if not _SAFE_NAME.fullmatch(artifact_type):
            raise DomainExecutionError("artifact_type", "artifact type is invalid")
        path = self.path(name)
        selected_media = media_type or _MEDIA_TYPES.get(path.suffix.casefold())
        if selected_media is None:
            raise DomainExecutionError("artifact_media", "artifact media type is unknown")
        self._files.append((artifact_type, selected_media, path))
        return path

    def write_json(self, name: str, artifact_type: str, value: Any) -> Path:
        path = self.add_file(name, artifact_type, media_type="application/json")
        path.write_text(canonical_json(value) + "\n", encoding="utf-8")
        os.chmod(path, 0o600)
        return path

    def write_text(
        self,
        name: str,
        artifact_type: str,
        value: str,
        *,
        media_type: str | None = None,
    ) -> Path:
        path = self.add_file(name, artifact_type, media_type=media_type)
        path.write_text(value, encoding="utf-8", newline="\n")
        os.chmod(path, 0o600)
        return path

    def write_bytes(
        self,
        name: str,
        artifact_type: str,
        value: bytes,
        *,
        media_type: str | None = None,
    ) -> Path:
        path = self.add_file(name, artifact_type, media_type=media_type)
        path.write_bytes(value)
        os.chmod(path, 0o600)
        return path

    def records(self, *, final: bool = False) -> tuple[ArtifactRecord, ...]:
        records: list[ArtifactRecord] = []
        for index, (artifact_type, media_type, staged) in enumerate(self._files, start=1):
            if not staged.is_file() or staged.is_symlink() or staged.stat().st_size <= 0:
                raise DomainExecutionError(
                    "artifact_missing", f"handler did not produce {staged.name!r}"
                )
            digest = sha256_file(staged)
            final_path = self.target / staged.name
            records.append(
                ArtifactRecord(
                    artifact_id=(
                        f"cad.{self.tool_id.replace('.', '-').replace('_', '-')}"
                        f".{self.authored_state_sha256[:16]}.{index:02d}"
                    ),
                    artifact_type=artifact_type,
                    media_type=media_type,
                    sha256=digest,
                    size_bytes=staged.stat().st_size,
                    path=final_path if final else staged,
                    generation=self.generation,
                    producer=DOMAIN_PROVIDER_ID,
                    authored_state_sha256=self.authored_state_sha256,
                )
            )
        return tuple(records)

    def commit(self) -> tuple[ArtifactRecord, ...]:
        self.records()
        if self.target.exists():
            if not self.target.is_dir() or self.target.is_symlink():
                raise DomainExecutionError("replay_target", "replay target is unsafe")
            self.cleanup()
            self._committed = True
            return ()
        os.replace(self.staging, self.target)
        self._committed = True
        return self._records_from_target()

    def _records_from_target(self) -> tuple[ArtifactRecord, ...]:
        records: list[ArtifactRecord] = []
        for index, (artifact_type, media_type, staged) in enumerate(self._files, start=1):
            path = self.target / staged.name
            records.append(
                ArtifactRecord(
                    artifact_id=(
                        f"cad.{self.tool_id.replace('.', '-').replace('_', '-')}"
                        f".{self.authored_state_sha256[:16]}.{index:02d}"
                    ),
                    artifact_type=artifact_type,
                    media_type=media_type,
                    sha256=sha256_file(path),
                    size_bytes=path.stat().st_size,
                    path=path,
                    generation=self.generation,
                    producer=DOMAIN_PROVIDER_ID,
                    authored_state_sha256=self.authored_state_sha256,
                )
            )
        return tuple(records)

    def cleanup(self) -> None:
        if self.staging.exists() and self.staging.is_dir() and not self.staging.is_symlink():
            shutil.rmtree(self.staging)

    def __enter__(self) -> "DomainWorkspace":
        return self

    def __exit__(self, _exc_type: object, _exc: object, _traceback: object) -> None:
        if not self._committed:
            self.cleanup()


def load_replay(target: Path, *, expected_state_sha256: str) -> dict[str, Any]:
    manifest = target / "result.json"
    if not manifest.is_file() or manifest.is_symlink():
        raise DomainExecutionError("replay_manifest", "replay manifest is unavailable")
    try:
        value = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DomainExecutionError("replay_manifest", "replay manifest is malformed") from exc
    if not isinstance(value, dict) or value.get("authored_state_sha256") != expected_state_sha256:
        raise DomainExecutionError("replay_binding", "replay manifest has a stale state binding")
    artifacts = value.get("artifacts")
    if not isinstance(artifacts, list):
        raise DomainExecutionError("replay_manifest", "replay artifacts are malformed")
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            raise DomainExecutionError("replay_manifest", "replay artifact is malformed")
        path = Path(str(artifact.get("path", "")))
        try:
            path.relative_to(target)
        except ValueError as exc:
            raise DomainExecutionError("replay_escape", "replay artifact escaped target") from exc
        if (
            not path.is_file()
            or path.is_symlink()
            or sha256_file(path) != artifact.get("sha256")
            or path.stat().st_size != artifact.get("size_bytes")
        ):
            raise DomainExecutionError("replay_tamper", "replay artifact identity changed")
    value["replayed"] = True
    return value
