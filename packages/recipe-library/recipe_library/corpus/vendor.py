"""Vendor the exact files selected by the corpus from local pinned checkouts.

This helper intentionally has no downloader.  Fetching and license review are
separate human-visible steps; this command only copies from checkouts whose
HEAD and LICENSE content match the pinned source table below.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


CORPUS_ROOT = Path(__file__).resolve().parent
RETRIEVAL_DATE = "2026-07-14"


@dataclass(frozen=True)
class SourcePin:
    checkout: str
    directory: str
    upstream_url: str
    commit: str
    license_spdx: str
    scripts: tuple[str, ...]
    notices: tuple[str, ...] = ()


CADQUERY_CORE_EXAMPLES = tuple(
    f"examples/{name}"
    for name in (
        "Ex001_Simple_Block.py",
        "Ex002_Block_With_Bored_Center_Hole.py",
        "Ex003_Pillow_Block_With_Counterbored_Holes.py",
        "Ex004_Extruded_Cylindrical_Plate.py",
        "Ex005_Extruded_Lines_and_Arcs.py",
        "Ex006_Moving_the_Current_Working_Point.py",
        "Ex007_Using_Point_Lists.py",
        "Ex008_Polygon_Creation.py",
        "Ex009_Polylines.py",
        "Ex010_Defining_an_Edge_with_a_Spline.py",
        "Ex011_Mirroring_Symmetric_Geometry.py",
        "Ex012_Creating_Workplanes_on_Faces.py",
        "Ex013_Locating_a_Workplane_on_a_Vertex.py",
        "Ex014_Offset_Workplanes.py",
        "Ex015_Rotated_Workplanes.py",
        "Ex016_Using_Construction_Geometry.py",
        "Ex017_Shelling_to_Create_Thin_Features.py",
        "Ex018_Making_Lofts.py",
        "Ex019_Counter_Sunk_Holes.py",
        "Ex020_Rounding_Corners_with_Fillets.py",
        "Ex021_Splitting_an_Object.py",
        "Ex022_Revolution.py",
        "Ex023_Sweep.py",
        "Ex024_Sweep_With_Multiple_Sections.py",
        "Ex025_Swept_Helix.py",
        "Ex026_Case_Seam_Lip.py",
        "Ex100_Lego_Brick.py",
        "Ex101_InterpPlate.py",
    )
)


SOURCE_PINS = (
    SourcePin(
        checkout="cq_warehouse",
        directory="cq_warehouse",
        upstream_url="https://github.com/gumyr/cq_warehouse",
        commit="daa46507ecc429c0e2dce11d9d5ffd09b12a42af",
        license_spdx="Apache-2.0",
        scripts=(
            "src/cq_warehouse/fastener.py",
            "src/cq_warehouse/thread.py",
            "src/cq_warehouse/bearing.py",
            "src/cq_warehouse/sprocket.py",
        ),
    ),
    SourcePin(
        checkout="cadquery-contrib",
        directory="cadquery-contrib",
        upstream_url="https://github.com/CadQuery/cadquery-contrib",
        commit="06b5e50a87fcf6808859f33d84e224fce675f8d7",
        license_spdx="MIT",
        scripts=(
            "examples/Parametric_Enclosure.py",
            "examples/Involute_Gear.py",
            "examples/cylindrical_gear.py",
        ),
    ),
    SourcePin(
        checkout="cadquery",
        directory="cadquery-core",
        upstream_url="https://github.com/CadQuery/cadquery",
        commit="3e34909cee8e595b4ff69b5350a0f90f9e6466c4",
        license_spdx="Apache-2.0",
        scripts=CADQUERY_CORE_EXAMPLES,
    ),
    SourcePin(
        checkout="cq_gears",
        directory="cq_gears",
        upstream_url="https://github.com/meadiode/cq_gears",
        commit="e73874cf17a25447a99b1e7c22a4d5af38560e9c",
        license_spdx="Apache-2.0",
        scripts=(
            "cq_gears/spur_gear.py",
            "cq_gears/bevel_gear.py",
            "cq_gears/rack_gear.py",
            "cq_gears/ring_gear.py",
            "cq_gears/worm_gear.py",
        ),
    ),
    SourcePin(
        checkout="build123d",
        directory="build123d",
        upstream_url="https://github.com/gumyr/build123d",
        commit="72cecc0f8950507e6cf4d150b0413ca4c7561d6d",
        license_spdx="Apache-2.0",
        scripts=tuple(
            f"examples/{name}"
            for name in (
                "cast_bearing_unit.py",
                "din_rail.py",
                "heat_exchanger.py",
                "key_cap.py",
                "lego.py",
                "maker_coin.py",
                "pegboard_j_hook.py",
                "pillow_block.py",
                "vase.py",
                "toy_truck.py",
            )
        ),
        notices=("NOTICE",),
    ),
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _verify_license(path: Path, spdx: str) -> None:
    text = path.read_text(encoding="utf-8", errors="strict")
    if spdx == "Apache-2.0" and "Apache License" not in text:
        raise ValueError(f"{path} is not an Apache-2.0 license file")
    if spdx == "MIT" and "MIT License" not in text:
        raise ValueError(f"{path} is not an MIT license file")


def vendor(checkout_root: Path, destination: Path = CORPUS_ROOT / "raw") -> None:
    for pin in SOURCE_PINS:
        checkout = checkout_root / pin.checkout
        head = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        if head != pin.commit:
            raise ValueError(f"{pin.checkout} HEAD {head} does not match pin {pin.commit}")
        license_path = checkout / "LICENSE"
        _verify_license(license_path, pin.license_spdx)

        target = destination / pin.directory
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        shutil.copyfile(license_path, target / "LICENSE")
        for notice in pin.notices:
            shutil.copyfile(checkout / notice, target / notice)

        file_digests: dict[str, str] = {}
        for relative in pin.scripts:
            source = checkout / relative
            if not source.is_file():
                raise FileNotFoundError(source)
            output = target / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, output)
            file_digests[relative] = _sha256(output)

        provenance = {
            "upstream_url": pin.upstream_url,
            "commit": pin.commit,
            "license_spdx": pin.license_spdx,
            "retrieval_date": RETRIEVAL_DATE,
            "license_file": "LICENSE",
            "license_sha256": _sha256(target / "LICENSE"),
            "files": file_digests,
        }
        (target / "PROVENANCE.json").write_text(
            json.dumps(provenance, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("checkout_root", type=Path)
    parser.add_argument("--destination", type=Path, default=CORPUS_ROOT / "raw")
    args = parser.parse_args()
    vendor(args.checkout_root, args.destination)


if __name__ == "__main__":
    main()
