"""Truthful legacy release benchmark registry.

The registry distinguishes runnable canonical contracts from deliberately
disabled request variants.  A disabled benchmark is never silently skipped:
it carries a concrete reason that is rendered by ``evals.run --list`` and the
suite summary. The bracket product adapter remains intentionally absent from
this model-backed registry; its model-free mechanical fixture lives in
``evals.mechanical_cases``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Mapping

REPO_ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = REPO_ROOT / "examples"
ORCHESTRATOR = REPO_ROOT / "packages" / "agent-orchestrator" / "agent_orchestrator"

RunnerKind = Literal["canonical_example", "enclosure_brief"]


@dataclass(frozen=True, init=False)
class ReferenceEvidenceContract:
    """Exact hash-bound reference geometry required by a passing benchmark."""

    component_id: str
    interface_id: str
    input_artifact_id: str
    input_path: str
    probe_ids: tuple[str, ...]
    _provenance_json: str = field(repr=False)

    def __init__(
        self,
        *,
        component_id: str,
        interface_id: str,
        input_artifact_id: str,
        input_path: str,
        provenance: Mapping[str, object],
        probe_ids: tuple[str, ...],
    ) -> None:
        """Freeze provenance as canonical JSON instead of a mutable nested dict."""

        try:
            canonical = json.dumps(
                dict(provenance),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            )
            decoded = json.loads(canonical)
        except (TypeError, ValueError) as exc:
            raise ValueError("reference evidence provenance must be canonical JSON") from exc
        if not isinstance(decoded, dict):
            raise ValueError("reference evidence provenance must be an object")

        object.__setattr__(self, "component_id", component_id)
        object.__setattr__(self, "interface_id", interface_id)
        object.__setattr__(self, "input_artifact_id", input_artifact_id)
        object.__setattr__(self, "input_path", input_path)
        object.__setattr__(self, "probe_ids", tuple(probe_ids))
        object.__setattr__(self, "_provenance_json", canonical)
        self.__post_init__()

    def __post_init__(self) -> None:
        if not all(
            value and value.strip()
            for value in (
                self.component_id,
                self.interface_id,
                self.input_artifact_id,
                self.input_path,
            )
        ):
            raise ValueError("reference evidence identifiers and path must be non-empty")
        if not self.input_path.startswith("inputs/"):
            raise ValueError("reference evidence input path must be under inputs/")
        if not self.probe_ids or len(set(self.probe_ids)) != len(self.probe_ids):
            raise ValueError("reference evidence probe IDs must be non-empty and unique")

    @property
    def provenance(self) -> dict[str, object]:
        """Return a detached view; callers cannot mutate the stored contract."""

        value = json.loads(self._provenance_json)
        if not isinstance(value, dict):  # pragma: no cover - constructor closes this
            raise AssertionError("canonical provenance is not an object")
        return value

    def to_dict(self) -> dict[str, object]:
        return {
            "component_id": self.component_id,
            "interface_id": self.interface_id,
            "input_artifact_id": self.input_artifact_id,
            "input_path": self.input_path,
            "provenance": self.provenance,
            "probe_ids": list(self.probe_ids),
        }


@dataclass(frozen=True)
class Benchmark:
    id: str
    job_class: Literal["camera_mount", "electronics_enclosure", "adapter_plate"]
    title: str
    request_text: str
    runner: RunnerKind
    target: Path | None
    enabled: bool
    disabled_reason: str | None = None
    request_params: dict[str, object] = field(default_factory=dict)
    reference_components: tuple[str, ...] = ()
    required_entity_ids: tuple[str, ...] = ()
    expected_break: bool = False
    expected_pass: bool = True
    expected_gap_reason: str | None = None
    required_reference_evidence: tuple[ReferenceEvidenceContract, ...] = ()

    def __post_init__(self) -> None:
        if self.enabled:
            if self.target is None:
                raise ValueError(f"enabled benchmark {self.id!r} requires a target")
            if self.disabled_reason is not None:
                raise ValueError(
                    f"enabled benchmark {self.id!r} cannot have a disabled reason"
                )
        elif not self.disabled_reason or not self.disabled_reason.strip():
            raise ValueError(
                f"disabled benchmark {self.id!r} requires an actionable reason"
            )
        if self.expected_break and not self.enabled:
            raise ValueError(
                f"disabled benchmark {self.id!r} cannot advertise break mode"
            )
        if self.expected_pass and self.expected_gap_reason is not None:
            raise ValueError(
                f"passing benchmark {self.id!r} cannot have an expected gap reason"
            )
        if self.enabled and not self.expected_pass and not (
            self.expected_gap_reason and self.expected_gap_reason.strip()
        ):
            raise ValueError(
                f"non-passing benchmark {self.id!r} requires an expected gap reason"
            )

    @property
    def runnable(self) -> bool:
        return self.enabled and self.target is not None


BENCHMARKS: list[Benchmark] = [
    Benchmark(
        id="cam-01-picam-rail",
        job_class="camera_mount",
        title="Pi HQ camera on 2020 rail",
        request_text=(
            "Mount a Raspberry Pi HQ camera to a 20x20mm V-slot rail, lens "
            "centered, 4mm standoff off the rail face."
        ),
        runner="canonical_example",
        target=EXAMPLES / "camera_mount" / "run.py",
        enabled=True,
        required_entity_ids=(
            "prj-cam-mount-01",
            "cmp-picam-hq",
            "cmp-rail-2020",
            "cmp-mount-plate",
            "spec-mount-plate",
        ),
        expected_break=True,
        expected_pass=True,
        required_reference_evidence=(
            ReferenceEvidenceContract(
                component_id="cmp-picam-hq",
                interface_id="ifc-picam-holes",
                input_artifact_id="inp-rpi-hq-camera-mount-v1",
                input_path="inputs/catalog-camera-rpi-hq-camera-mount-v1.step",
                provenance={
                    "source": "lattice.catalog.rpi_hq_camera_mount_fixture",
                    "approval": "catalog_approved",
                    "generator": "cadquery.rpi_hq_camera_mounting_board",
                    "catalog_key": "rpi-hq-cam-v1",
                    "scope": "mounting_interface_only",
                    "dimensions_mm": [38.0, 38.0, 1.6],
                    "mount_points_mm": [
                        [-15.0, -15.0],
                        [-15.0, 15.0],
                        [15.0, -15.0],
                        [15.0, 15.0],
                    ],
                    "hole_diameter_mm": 2.7,
                },
                probe_ids=tuple(f"ifc-picam-holes-{index}" for index in range(4)),
            ),
        ),
    ),
    Benchmark(
        id="cam-02-gopro-imperial",
        job_class="camera_mount",
        title="GoPro mount, imperial spec",
        request_text=(
            "I need a bracket that holds my GoPro Hero on a 1/4-20 tripod "
            "screw, plate about 2 inches square, 0.15in thick."
        ),
        runner="canonical_example",
        target=None,
        enabled=False,
        disabled_reason=(
            "no canonical GoPro/1-4-20 intake adapter or validated product fixture"
        ),
    ),
    Benchmark(
        id="cam-03-webcam-underspecified",
        job_class="camera_mount",
        title="Webcam mount (under-specified)",
        request_text="mount my webcam above the monitor",
        runner="canonical_example",
        target=None,
        enabled=False,
        disabled_reason=(
            "request lacks monitor and webcam interfaces and no clarification workflow "
            "is implemented for this family"
        ),
    ),
    Benchmark(
        id="enc-01-modern-reference-box",
        job_class="electronics_enclosure",
        title="Modern USB-C ventilated reference-board enclosure",
        request_text=(
            "Design a screw-lid electronics enclosure around the approved measured "
            "60x40mm PCB STEP reference, with a cleared USB-C opening, three protected "
            "ventilation slots, and verified component-height clearance."
        ),
        runner="enclosure_brief",
        target=ORCHESTRATOR / "enclosure_intake.py",
        enabled=True,
        request_params={
            "pcb_x_mm": 60.0,
            "pcb_y_mm": 40.0,
            "pcb_thickness_mm": 1.6,
            "pcb_hole_pitch_x_mm": 52.0,
            "pcb_hole_pitch_y_mm": 32.0,
            "floor_thickness_mm": 2.0,
            "wall_thickness_mm": 2.0,
            "enclosure_height_mm": 20.0,
            "inner_clearance_mm": 12.0,
            "standoff_height_mm": 5.0,
            "standoff_od_mm": 7.0,
            "lid_thickness_mm": 2.0,
            "corner_inset_mm": 12.0,
            "fillet_mm": 3.0,
            "connector_type": "usb_c",
            "connector_wall": "+x",
            "connector_center_u_mm": -15.0,
            "connector_center_z_mm": 8.0,
            "connector_clearance_mm": 0.3,
            "vent_wall": "+x",
            "vent_count": 3,
            "vent_slot_width_mm": 4.0,
            "vent_slot_height_mm": 4.0,
            "vent_spacing_mm": 2.0,
            "vent_center_u_mm": 18.0,
            "vent_center_z_mm": 10.0,
            "vent_min_ligament_mm": 2.0,
            "component_height_mm": 6.0,
            "component_height_provenance": "user",
            "component_min_clearance_mm": 2.0,
        },
        reference_components=("cmp-pcb",),
        required_entity_ids=(
            "req-usb-c-access",
            "req-ventilation",
            "req-component-height",
            "ifc-base-usb-c-port",
            "ifc-base-ventilation",
            "ifc-pcb-height-envelope",
            "cmp-pcb",
            "spec-enc-base",
            "spec-enc-lid",
        ),
        expected_pass=True,
    ),
    Benchmark(
        id="enc-02-project-box-imperial",
        job_class="electronics_enclosure",
        title="Project box, imperial",
        request_text=(
            "Need a project box about 4in x 3in x 1.5in with 4 corner "
            "standoffs for M3 heat-set inserts and a lid that screws down."
        ),
        runner="enclosure_brief",
        target=None,
        enabled=False,
        disabled_reason=(
            "the canonical enclosure planner accepts explicit millimeter parameters; "
            "free-text imperial dimension normalization is not implemented"
        ),
    ),
    Benchmark(
        id="enc-03-din-rail-overspecified",
        job_class="electronics_enclosure",
        title="DIN-rail enclosure (over-specified)",
        request_text=(
            "DIN rail (35mm top-hat, EN 50022) mount enclosure, 90mm wide x "
            "58mm tall x 45mm deep, PC/ABS blend, wall 1.8mm +/-0.1mm, clip "
            "must survive a 10N pull test."
        ),
        runner="enclosure_brief",
        target=None,
        enabled=False,
        disabled_reason=(
            "DIN-rail clip geometry and physical 10N load validation are not implemented"
        ),
    ),
    Benchmark(
        id="adp-01-nema17-cam",
        job_class="adapter_plate",
        title="NEMA17 to camera-mount adapter",
        request_text=(
            "Adapter plate between a NEMA17 stepper face and a camera-mount "
            "bracket, center pilot bore for the shaft, 5mm thick."
        ),
        runner="canonical_example",
        target=EXAMPLES / "adapter_plate" / "run.py",
        enabled=True,
        required_entity_ids=(
            "prj-adapter-plate-01",
            "cmp-nema17",
            "cmp-cam-target",
            "cmp-adapter",
            "spec-adapter",
        ),
        expected_break=True,
        expected_pass=True,
    ),
    Benchmark(
        id="adp-02-vesa-imperial",
        job_class="adapter_plate",
        title="VESA to arm adapter, imperial",
        request_text=(
            "Need a 1/4in thick adapter so my monitor arm (VESA 100mm) fits "
            "a 3in bolt pattern on the wall bracket."
        ),
        runner="canonical_example",
        target=None,
        enabled=False,
        disabled_reason=(
            "no canonical VESA-to-imperial bolt-pattern adapter fixture or intake adapter"
        ),
    ),
]


def enabled_benchmarks() -> list[Benchmark]:
    """Return the deterministic release order for runnable targets."""
    return [benchmark for benchmark in BENCHMARKS if benchmark.runnable]
