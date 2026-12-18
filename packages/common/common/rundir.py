"""Run directory convention:

runs/<run_id>/
  state/            # design-state store (entities + versions)
  attempts/<part_id>/attempt-N/   # script.py, part.step/.stl/.glb, facts.json,
                                  # postconditions.json, metadata.json, stdout.txt
  artifacts/        # final exports, bom.csv, report.md, scene.json, package.zip
  events.jsonl      # structured run events
"""

from __future__ import annotations

from pathlib import Path


class RunDir:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    @property
    def state(self) -> Path:
        return self._ensure(self.root / "state")

    @property
    def artifacts(self) -> Path:
        return self._ensure(self.root / "artifacts")

    @property
    def events_file(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root / "events.jsonl"

    def attempt(self, part_id: str, n: int) -> Path:
        return self._ensure(self.root / "attempts" / part_id / f"attempt-{n}")

    def attempts_for(self, part_id: str) -> list[Path]:
        base = self.root / "attempts" / part_id
        return sorted(base.glob("attempt-*")) if base.exists() else []

    def next_attempt_index(self, part_id: str) -> int:
        # Attempt directories can contain gaps after a process interruption.
        # Counting them can therefore overwrite an existing tail directory.
        # Numbering is only collision avoidance; checkpoint state remains the
        # authority for whether an attempt may be reused.
        indices = []
        for path in self.attempts_for(part_id):
            suffix = path.name.removeprefix("attempt-")
            if suffix.isdigit():
                indices.append(int(suffix))
        return max(indices, default=0) + 1

    @staticmethod
    def _ensure(p: Path) -> Path:
        p.mkdir(parents=True, exist_ok=True)
        return p
