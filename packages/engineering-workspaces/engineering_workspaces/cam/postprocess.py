"""Static, allowlisted neutral G-code postprocessor boundary."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import CamValidationError, PostprocessorDefinition, ToolpathPlan, digest_data

_SAFE_LINE = re.compile(
    r"^(?:G(?:0|1|2|3|17|21|90)(?: [XYZIJKF]-?[0-9]+(?:\.[0-9]+)?)*)$"
)


def _number(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def builtin_postprocessor() -> PostprocessorDefinition:
    payload = {
        "id": "lattice.neutral.metric.absolute",
        "version": "1.0.0",
        "dialect": "lattice-neutral-gcode-v1",
        "supported_motion": ["arc", "feed", "helix", "plunge", "rapid"],
        "supported_cycles": ["drill", "peck", "spot"],
        "metric_only": True,
        "absolute_only": True,
    }
    return PostprocessorDefinition(
        id=payload["id"],
        version=payload["version"],
        digest=digest_data(payload),
    )


@dataclass(frozen=True, slots=True)
class PostprocessorRegistry:
    definitions: tuple[PostprocessorDefinition, ...] = (builtin_postprocessor(),)

    def __post_init__(self) -> None:
        keys = [(item.id, item.version) for item in self.definitions]
        if len(set(keys)) != len(keys):
            raise CamValidationError("duplicate static postprocessor registration")

    def resolve(self, identifier: str, version: str) -> PostprocessorDefinition:
        for definition in self.definitions:
            if definition.id == identifier and definition.version == version:
                return definition
        raise CamValidationError("postprocessor is not present in the static registry")


def validate_safe_gcode(content: bytes) -> None:
    try:
        text = content.decode("ascii")
    except UnicodeDecodeError as exc:
        raise CamValidationError("neutral G-code must be ASCII") from exc
    if len(content) > 16 * 1024 * 1024:
        raise CamValidationError("neutral G-code exceeds the byte bound")
    lines = text.splitlines()
    if len(lines) < 6 or not lines[0].startswith("; LATTICE NEUTRAL CAM"):
        raise CamValidationError("neutral G-code is missing its unapproved header")
    if lines[1:4] != ["; APPROVAL=UNAPPROVED MACHINE_READY=FALSE", "G21", "G90"]:
        raise CamValidationError("neutral G-code preamble is not allowlisted")
    for line in lines:
        if not line or line.startswith(";"):
            continue
        if not _SAFE_LINE.fullmatch(line):
            raise CamValidationError("neutral G-code contains a non-allowlisted command")


def postprocess_plan(plan: ToolpathPlan, definition: PostprocessorDefinition) -> bytes:
    """Translate neutral TPIR using code-only, statically registered behavior."""

    registered = PostprocessorRegistry().resolve(definition.id, definition.version)
    if registered.digest != definition.digest:
        raise CamValidationError("postprocessor digest does not match static registration")
    lines = [
        "; LATTICE NEUTRAL CAM V1 - NOT FOR DIRECT MACHINE EXECUTION",
        "; APPROVAL=UNAPPROVED MACHINE_READY=FALSE",
        "G21",
        "G90",
        "G17",
        f"; PLAN_SHA256={plan.sha256}",
    ]
    operation_id: str | None = None
    for motion in plan.motions:
        if motion.kind not in definition.supported_motion:
            raise CamValidationError("plan motion is unsupported by the selected postprocessor")
        if motion.kind in {"arc", "helix"} and abs(motion.turns - 1.0) > 1e-12:
            raise CamValidationError("neutral post requires one explicit turn per arc block")
        if motion.operation_id != operation_id:
            operation_id = motion.operation_id
            lines.append(f"; OPERATION={operation_id} TOOL={motion.tool_id}")
        code = {"rapid": "G0", "feed": "G1", "plunge": "G1"}.get(motion.kind)
        if code is None:
            code = "G2" if motion.clockwise else "G3"
        words = [
            code,
            f"X{_number(motion.end_mm[0])}",
            f"Y{_number(motion.end_mm[1])}",
            f"Z{_number(motion.end_mm[2])}",
        ]
        if motion.center_mm is not None:
            words.extend(
                (
                    f"I{_number(motion.center_mm[0] - motion.start_mm[0])}",
                    f"J{_number(motion.center_mm[1] - motion.start_mm[1])}",
                )
            )
        if motion.feed_mm_min is not None:
            words.append(f"F{_number(motion.feed_mm_min)}")
        lines.append(" ".join(words))
    lines.append("; END - HUMAN MANUFACTURING APPROVAL REQUIRED")
    content = ("\n".join(lines) + "\n").encode("ascii")
    validate_safe_gcode(content)
    return content
