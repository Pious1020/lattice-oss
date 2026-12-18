from __future__ import annotations

import copy
import math

import pytest

from cad_feature_tools import TOOL_VERSION, create_provider
from cad_ir import (
    ArcEntity,
    Body,
    CircleEntity,
    CoordinateFrame,
    LineEntity,
    ParametricDocument,
    Point2D,
    Sketch,
)


def _call(tmp_path, *, call_id, tool_id, arguments, generation):
    return create_provider(artifact_root=tmp_path).execute(
        {
            "call_id": call_id,
            "tool_id": tool_id,
            "tool_version": TOOL_VERSION,
            "arguments": arguments,
            "workspace": str(tmp_path),
            "generation": generation,
            "dry_run": False,
        }
    )


def test_sketch_rectangle_document_extrudes_by_stable_sketch_id_without_reshaping(
    tmp_path,
):
    sketch_result = _call(
        tmp_path,
        call_id="call-shared-rectangle",
        tool_id="sketch.rectangle",
        generation="generation-shared-sketch",
        arguments={
            "document_id": "document-shared-profile",
            "body_id": "body-shared-profile",
            "sketch_id": "sketch-shared-profile",
            "feature_id": "rectangle-shared-profile",
            "mode": "center",
            "center": [0, 0],
            "width": 20,
            "height": 10,
        },
    )
    assert sketch_result["status"] == "success", sketch_result
    shared_document = sketch_result["artifacts"]["canonical_ir"]

    # Compatibility aliases remain available, while the shared collections are
    # a strict ParametricDocument-v2 payload when selected by their public fields.
    core_payload = {
        field: shared_document[field] for field in ParametricDocument.model_fields
    }
    validated = ParametricDocument.model_validate(core_payload)
    assert validated.id == "document-shared-profile"
    assert validated.sketches[0].id == "sketch-shared-profile"
    assert validated.sketches[0].body_id == "body-shared-profile"
    assert validated.frames[0].id == "frame-xy"
    assert shared_document["sketch"] == shared_document["sketches"][0]

    unchanged = copy.deepcopy(shared_document)
    solid_result = _call(
        tmp_path,
        call_id="call-shared-extrude",
        tool_id="solid.extrude",
        generation="generation-shared-solid",
        arguments={
            # Pass the provider artifact itself.  The client neither flattens the
            # sketch entities nor reconstructs a rectangle profile.
            "document": shared_document,
            "profile": {"sketch_id": validated.sketches[0].id},
            "distance": 5,
            "operation": "new",
            "feature_id": "feature-shared-extrude",
        },
    )

    assert shared_document == unchanged
    assert solid_result["status"] == "success", solid_result
    assert solid_result["error"] is None
    assert solid_result["measurements"]["volume_mm3"] == pytest.approx(1000)
    assert solid_result["measurements"]["solid_count"] == 1
    solid_ir = solid_result["artifacts"]["canonical_ir"]
    assert solid_ir["document_id"] == "document-shared-profile"
    assert solid_ir["sketches"][0]["id"] == "sketch-shared-profile"
    assert solid_ir["features"][-1]["id"] == "feature-shared-extrude"


def test_mixed_curve_provider_profile_seals_repeatable_measured_artifacts(tmp_path):
    def point(x, y):
        return Point2D(x=x, y=y)

    document = ParametricDocument(
        id="document-provider-capsule",
        name="Provider capsule profile",
        frames=(CoordinateFrame(id="frame-xy"),),
        bodies=(Body(id="body-main", name="Main", frame_id="frame-xy"),),
        sketches=(
            Sketch(
                id="sketch-provider-capsule",
                frame_id="frame-xy",
                body_id="body-main",
                entities=(
                    LineEntity(
                        id="curve-z-top",
                        start=point(10, 5),
                        end=point(-10, 5),
                    ),
                    ArcEntity(
                        id="curve-b-left",
                        center=point(-10, 0),
                        radius_mm=5,
                        start=point(-10, 5),
                        end=point(-10, -5),
                        clockwise=False,
                        sweep_degrees=180,
                        source_mode="three_points",
                        through_point=point(-15, 0),
                    ),
                    LineEntity(
                        id="curve-y-bottom",
                        start=point(10, -5),
                        end=point(-10, -5),
                    ),
                    ArcEntity(
                        id="curve-a-right",
                        center=point(10, 0),
                        radius_mm=5,
                        start=point(10, -5),
                        end=point(10, 5),
                        clockwise=False,
                        sweep_degrees=180,
                        source_mode="three_points",
                        through_point=point(15, 0),
                    ),
                    CircleEntity(id="port-center", center=point(0, 0), radius_mm=2),
                    LineEntity(
                        id="construction-centerline",
                        start=point(-20, 0),
                        end=point(20, 0),
                        construction=True,
                    ),
                ),
            ),
        ),
    )
    payload = document.model_dump(mode="json")

    results = [
        _call(
            tmp_path,
            call_id="call-provider-capsule",
            tool_id="solid.extrude",
            generation=generation,
            arguments={
                "document": payload,
                "profile": {"sketch_id": "sketch-provider-capsule"},
                "distance": 4,
                "operation": "new",
                "feature_id": "feature-provider-capsule",
            },
        )
        for generation in ("generation-provider-capsule-a", "generation-provider-capsule-b")
    ]

    for result in results:
        assert result["status"] == "success", result
        assert result["measurements"]["bbox_mm"] == {
            "min": pytest.approx([-15, -5, 0]),
            "max": pytest.approx([15, 5, 4]),
        }
        assert result["measurements"]["volume_mm3"] == pytest.approx(
            (200 + 21 * math.pi) * 4
        )
        assert result["measurements"]["face_count"] == 7
        assert result["measurements"]["solid_count"] == 1
        assert result["measurements"]["watertight"] is True
        assert result["evidence"]["artifacts"]["step_reimport_verified"] is True
        profile_evidence = result["evidence"]["profile_compilation"]
        assert profile_evidence["status"] == "passed"
        assert profile_evidence["toolchain"] == {
            "cadquery": "2.8.0",
            "ocp": "7.9.3.1",
        }
        assert profile_evidence["records"][0]["curve_counts"] == {
            "arc": 2,
            "circle": 1,
            "line": 2,
        }
        assert profile_evidence["records"][0]["construction_entity_count"] == 1
        assert profile_evidence["records"][0]["hole_count"] == 1
        assert profile_evidence["records"][0]["profile_area_mm2"] == pytest.approx(
            200 + 21 * math.pi
        )
        files = {item["artifact_type"]: item for item in result["artifacts"]["files"]}
        for artifact_type in ("step", "stl", "gltf"):
            assert len(files[artifact_type]["sha256"]) == 64
            assert files[artifact_type]["size_bytes"] > 0

    first_files = {
        item["artifact_type"]: item["sha256"]
        for item in results[0]["artifacts"]["files"]
    }
    second_files = {
        item["artifact_type"]: item["sha256"]
        for item in results[1]["artifacts"]["files"]
    }
    assert {key: first_files[key] for key in ("step", "stl", "gltf")} == {
        key: second_files[key] for key in ("step", "stl", "gltf")
    }
