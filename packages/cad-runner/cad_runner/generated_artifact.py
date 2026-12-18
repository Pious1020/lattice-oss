"""Contained verifier for one model-authored STEP and its canonical STL.

The trusted parent freezes and hash-binds the STEP before launching this fixed
entry point with the strong ``generated_cad`` profile.  Native OpenCascade
parsing stays inside this killable process.  The only STL accepted downstream
is re-tessellated here from the independently imported single STEP solid.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import sys
import tempfile
import traceback
from pathlib import Path


_CONFIG_KEYS = {
    "canonical_stl_path",
    "expected_solid_count",
    "source_path",
    "source_sha256",
    "source_size_bytes",
}
_MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
_TESSELLATION_TOLERANCE_MM = 0.001
_TESSELLATION_ANGULAR_TOLERANCE = 0.05
# The first rung is the setting every part used before a swept thread existed, so every
# part that passes today accepts on rung one and gets byte-identical output. Coarsening is
# a FALLBACK, reached only by a part the fine setting cannot mesh within the verifier's
# bounds.
#
# Coarse-first is cheaper -- a threaded part pays ~330 CPU seconds for a fine mesh it then
# discards -- and it is NOT what broke the connecting rod. That was the ladder being run on
# a multi-body compound, which is not a single closed mesh; see the caller. Fine-first is
# kept anyway because it is byte-identical on rung one BY CONSTRUCTION, and the cost buys
# that guarantee without needing a measurement to defend it.
_TESSELLATION_LADDER = (
    (_TESSELLATION_TOLERANCE_MM, _TESSELLATION_ANGULAR_TOLERANCE),
    (0.01, 0.2),
)
# A generated request may describe one part or a bounded collection of parts.
# Each member solid is still independently reimported, proven valid, and
# re-tessellated from the exact STEP; the canonical STL is the whole compound.
_MAX_BODIES = 64


def tessellate_within_bounds(
    shape,
    output_path: Path,
    *,
    expected_volume_mm3: float | None = None,
    ladder: tuple[tuple[float, float], ...] = _TESSELLATION_LADDER,
) -> tuple[float, float]:
    """Write an STL at the coarsest setting that is still provably the same solid.

    One fixed tessellation setting cannot serve both a helix and a circlip. At 0.001 mm /
    0.05 rad a 922 mm^3 threaded bolt meshes to 4,404,178 triangles -- nine times the
    verifier's cap -- and is refused despite being a correct solid. Loosening the constant
    fixes the bolt and breaks 8 of 13 measured Geneva parts, every one on the volume check
    rather than the triangle cap, because a fixed angular tolerance costs a small round part
    a far larger fraction of its volume than it costs a large one.

    So the setting is a search, not a constant, and the accept test already existed. Each
    rung must produce a mesh that is both under the triangle cap and within
    `verify_stl_mesh`'s 0.1% volume bound; the first that does wins. The bolt is accepted on
    the coarse rung, and a part that needs the fine one falls through to it and gets the
    identical mesh it got before this existed.

    Returns the rung used. Raises the last verification failure if no rung satisfies both,
    because refusing with a stated reason is correct and a silently wrong mesh is not.
    """

    import cadquery as cq
    from OCP.BRepTools import BRepTools

    from cad_runner.stl_verifier import StlVerificationError, verify_stl_mesh

    workplane = shape if isinstance(shape, cq.Workplane) else cq.Workplane(obj=shape)
    if expected_volume_mm3 is None:
        expected_volume_mm3 = float(workplane.val().Volume())
    last_error: StlVerificationError | None = None
    for attempt, (linear, angular) in enumerate(ladder):
        # Clear the stored triangulation before a RETRY, never before the first attempt.
        #
        # OCC keeps the triangulation on the shape and will not replace a finer mesh with
        # a coarser one, so a retry that does not clean silently re-writes the previous
        # rung's mesh. But cleaning before the first attempt also discards triangulation
        # the shape already carried, and the from-scratch mesh is not the same mesh: doing
        # it unconditionally failed 4 of the connecting rod's 12 parameter sets with "STL
        # edge is shared by more than two triangles at triangle 5987", on parts that had
        # been green. Attempt one must be exactly what it was before this function existed.
        if attempt:
            BRepTools.Clean_s(workplane.val().wrapped)
        cq.exporters.export(
            workplane, str(output_path), tolerance=linear, angularTolerance=angular
        )
        try:
            verify_stl_mesh(
                output_path,
                expected_volume_mm3=float(expected_volume_mm3),
                maximum_volume_delta_fraction=0.001,
            )
        except StlVerificationError as error:
            last_error = error
            continue
        return (linear, angular)
    assert last_error is not None
    raise last_error


def _hash_regular_file(path: Path) -> tuple[str, int]:
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    digest = hashlib.sha256()
    size = 0
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or not 0 < before.st_size <= _MAX_ARTIFACT_BYTES
        ):
            raise ValueError("generated artifact must be a bounded regular file")
        while chunk := os.read(descriptor, 1024 * 1024):
            size += len(chunk)
            if size > _MAX_ARTIFACT_BYTES:
                raise ValueError("generated artifact exceeds its byte bound")
            digest.update(chunk)
        after = os.fstat(descriptor)
        at_path = os.stat(path, follow_symlinks=False)
    finally:
        os.close(descriptor)
    identity = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    if (
        not stat.S_ISREG(at_path.st_mode)
        or identity
        != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        or (before.st_dev, before.st_ino, before.st_size)
        != (at_path.st_dev, at_path.st_ino, at_path.st_size)
        or size != before.st_size
    ):
        raise ValueError("generated artifact changed while it was hashed")
    return digest.hexdigest(), size


def _load_config(path: Path) -> dict[str, object]:
    if path.is_symlink():
        raise ValueError("generated-artifact config must not be a symlink")
    raw = path.resolve(strict=True).read_bytes()
    if not raw or len(raw) > 16 * 1024:
        raise ValueError("generated-artifact config is outside its byte bound")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or set(payload) != _CONFIG_KEYS:
        raise ValueError("generated-artifact config has an invalid protocol shape")
    source_path = payload["source_path"]
    output_path = payload["canonical_stl_path"]
    digest = payload["source_sha256"]
    size = payload["source_size_bytes"]
    expected_solid_count = payload["expected_solid_count"]
    if (
        not isinstance(source_path, str)
        or not source_path
        or not isinstance(output_path, str)
        or not output_path
        or not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
        or isinstance(size, bool)
        or not isinstance(size, int)
        or not 0 < size <= _MAX_ARTIFACT_BYTES
        or isinstance(expected_solid_count, bool)
        or not isinstance(expected_solid_count, int)
        or not 1 <= expected_solid_count <= _MAX_BODIES
    ):
        raise ValueError("generated-artifact binding is invalid")
    source = Path(source_path)
    output = Path(output_path)
    if source.is_symlink() or output.is_symlink() or output.exists():
        raise ValueError("generated-artifact paths are invalid")
    if not source.resolve(strict=True).is_file():
        raise ValueError("generated-artifact STEP is unavailable")
    output_parent = output.parent.resolve(strict=True)
    if not output_parent.is_dir() or output.parent.is_symlink():
        raise ValueError("canonical STL parent is invalid")
    if Path(os.path.abspath(output.parent)) != output_parent:
        raise ValueError("canonical STL parent must not traverse a symlink")
    return payload


def _verify(payload: dict[str, object]) -> dict[str, object]:
    import cadquery as cq

    from cad_runner.step_measurements import measure_step_file
    from cad_runner.stl_verifier import verify_stl_body_meshes, verify_stl_mesh

    source_path = Path(str(payload["source_path"]))
    output_path = Path(str(payload["canonical_stl_path"]))
    expected_sha256 = str(payload["source_sha256"])
    expected_size = int(payload["source_size_bytes"])
    expected_solid_count = int(payload["expected_solid_count"])
    source_sha256, source_size = _hash_regular_file(source_path)
    if (source_sha256, source_size) != (expected_sha256, expected_size):
        raise ValueError("staged generated STEP does not match its provenance")

    measured = measure_step_file(source_path, expected_sha256=expected_sha256)
    measurement_status = measured.get("status")
    if measurement_status != "ok":
        raise ValueError(
            "generated STEP measurement failed: "
            f"status={measurement_status!r}, error_type={measured.get('error_type')!r}"
        )
    facts = measured.get("facts")
    if not isinstance(facts, dict):
        raise ValueError("generated STEP measurement returned no facts")
    measurement_kind = facts.get("kind")
    if measurement_kind != "verified_step_measurements":
        raise ValueError(
            "generated STEP measurement kind is invalid: "
            f"measured {measurement_kind!r}"
        )
    measured_sha256 = facts.get("source_sha256")
    if measured_sha256 != expected_sha256:
        raise ValueError(
            "generated STEP measurement provenance hash mismatch: "
            f"expected {expected_sha256}, measured {measured_sha256!r}"
        )
    measured_size = facts.get("source_size_bytes")
    if measured_size != expected_size:
        raise ValueError(
            "generated STEP measurement provenance size mismatch: "
            f"expected {expected_size}, measured {measured_size!r}"
        )
    solid_count = facts.get("solid_count")
    if isinstance(solid_count, bool) or not isinstance(solid_count, int):
        raise ValueError(
            "generated STEP measurement returned an invalid solid count: "
            f"measured {solid_count!r}"
        )
    if solid_count != expected_solid_count:
        raise ValueError(
            "generated STEP solid count does not match its declaration: "
            f"declared {expected_solid_count}, measured {solid_count}"
        )
    is_valid = facts.get("is_valid")
    if is_valid is not True:
        raise ValueError(
            "generated STEP contains an invalid solid: "
            f"is_valid={is_valid!r}, solid_count={solid_count}"
        )
    volume = facts.get("volume_mm3")
    if (
        isinstance(volume, bool)
        or not isinstance(volume, (int, float))
        or not math.isfinite(float(volume))
        or float(volume) <= 0.0
    ):
        raise ValueError("generated STEP has invalid volume evidence")

    imported = cq.importers.importStep(str(source_path))
    solids = imported.solids().vals()
    if len(solids) != solid_count or not all(solid.isValid() for solid in solids):
        raise ValueError("generated STEP reimport is not a matching set of valid solids")
    export_shape = (
        solids[0]
        if solid_count == 1
        else cq.Compound.makeCompound(solids)
    )
    if expected_solid_count == 1:
        chosen_tessellation = tessellate_within_bounds(
            cq.Workplane(obj=export_shape),
            output_path,
            expected_volume_mm3=float(volume),
        )
    else:
        # ONE SOLID ONLY. A compound of several bodies is not a single closed mesh, and
        # applying `verify_stl_mesh` to it is wrong: where two bodies touch, an edge is
        # genuinely shared by more than two triangles. The pre-existing code never checked
        # the compound for exactly this reason -- it proves the members instead, with
        # `verify_stl_body_meshes` below. Running the ladder here anyway failed 4 of the
        # connecting rod's 12 parameter sets with "STL edge is shared by more than two
        # triangles at triangle 5987", and the mesh was not the defect; the check was.
        cq.exporters.export(
            cq.Workplane(obj=export_shape),
            str(output_path),
            tolerance=_TESSELLATION_TOLERANCE_MM,
            angularTolerance=_TESSELLATION_ANGULAR_TOLERANCE,
        )
        chosen_tessellation = (
            _TESSELLATION_TOLERANCE_MM,
            _TESSELLATION_ANGULAR_TOLERANCE,
        )
    stl_sha256, stl_size = _hash_regular_file(output_path)
    if expected_solid_count == 1:
        mesh = verify_stl_mesh(
            output_path,
            expected_volume_mm3=float(volume),
            maximum_volume_delta_fraction=0.001,
        ).as_metadata()
    else:
        with tempfile.TemporaryDirectory(
            prefix=".lattice-body-stl-",
            dir=output_path.parent,
        ) as body_root:
            body_meshes: list[tuple[Path, float]] = []
            for index, solid in enumerate(solids):
                body_path = Path(body_root) / f"body-{index:04d}.stl"
                solid_volume = float(solid.Volume())
                if not math.isfinite(solid_volume) or solid_volume <= 0.0:
                    raise ValueError("generated STEP body has invalid volume evidence")
                # NOT the ladder. A member body is proven by `verify_stl_body_meshes`
                # over the whole set, which is a different and more forgiving test than
                # `verify_stl_mesh` on one body: running the ladder here failed 4 of the
                # connecting rod's 12 parameter sets with "STL edge is shared by more than
                # two triangles", on bodies the aggregate check accepts. The measured
                # defect was on the canonical single-solid export, so that is the only
                # place the ladder belongs until a multi-body part actually blows the cap.
                cq.exporters.export(
                    cq.Workplane(obj=solid),
                    str(body_path),
                    tolerance=_TESSELLATION_TOLERANCE_MM,
                    angularTolerance=_TESSELLATION_ANGULAR_TOLERANCE,
                )
                body_meshes.append((body_path, solid_volume))
            mesh = verify_stl_body_meshes(
                body_meshes,
                expected_solid_count=expected_solid_count,
                expected_total_volume_mm3=float(volume),
                maximum_volume_delta_fraction=0.001,
            ).as_metadata()
    final_sha256, final_size = _hash_regular_file(source_path)
    if (final_sha256, final_size) != (source_sha256, source_size):
        raise ValueError("generated STEP changed during contained verification")
    return {
        "kind": "verified_generated_step_artifact",
        "source_sha256": source_sha256,
        "source_size_bytes": source_size,
        "canonical_stl_sha256": stl_sha256,
        "canonical_stl_size_bytes": stl_size,
        "solid_count": solid_count,
        "is_valid": True,
        "bounding_box_mm": facts.get("bounding_box_mm"),
        "center_of_mass_mm": facts.get("center_of_mass_mm"),
        # Forward the feature censuses the STEP measurement already took. Without
        # these two integers a downstream verifier cannot settle "this part has no
        # holes" either way, because the only other hole evidence is pattern
        # metrology -- which needs holes to exist before it can describe them.
        "hole_count": facts.get("hole_count"),
        "cylindrical_surface_count": facts.get("cylindrical_surface_count"),
        # One bounded namespace of scalars, so a new measurement is a catalogue
        # entry rather than a migration of every contract it has to cross.
        "scalar_measurements": facts.get("scalar_measurements") or {},
        "volume_mm3": float(volume),
        "solids": facts.get("solids"),
        "stl_mesh": mesh,
        # The rung actually used, not the constant. A part whose mesh needed coarsening
        # must say so in its own record.
        "tessellation": {
            "linear_tolerance_mm": chosen_tessellation[0],
            "angular_tolerance": chosen_tessellation[1],
        },
    }


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m cad_runner.generated_artifact CONFIG.json")
    try:
        payload = _load_config(Path(sys.argv[1]))
        facts = _verify(payload)
        print(json.dumps({"status": "ok", "facts": facts}, allow_nan=False))
    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:2_000],
                    "traceback": traceback.format_exc()[-3_000:],
                }
            )
        )


if __name__ == "__main__":
    main()
