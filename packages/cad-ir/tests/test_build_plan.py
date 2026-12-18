from __future__ import annotations

import hashlib

import pytest
from pydantic import ValidationError

from cad_ir import (
    BuildPlan,
    FeatureChecklistItem,
    FeatureNode,
    ParametricProvenance,
    RequestedFeature,
)


def test_build_plan_rejects_a_silently_dropped_requested_feature():
    request_hash = hashlib.sha256(b"make a bracket with two holes").hexdigest()

    with pytest.raises(ValidationError, match="neither fully represented nor unmet"):
        BuildPlan(
            id="build-plan-bracket",
            object_type="bracket",
            request_sha256=request_hash,
            nodes=(
                FeatureNode(
                    id="bracket-body",
                    kind="solid.extrude",
                    parameters={"profile": {"type": "rectangle"}, "distance": 5},
                ),
            ),
            requested_features=(
                RequestedFeature(
                    id="mounting-holes",
                    description="two mounting holes",
                    acceptable_kinds=("solid.hole",),
                    minimum_count=2,
                ),
            ),
            checklist=(
                FeatureChecklistItem(
                    id="mounting-holes",
                    description="two mounting holes",
                    requested=True,
                    status="present",
                    node_ids=("bracket-body",),
                ),
            ),
        )


def test_build_plan_counts_batched_feature_positions_as_real_instances():
    request_hash = hashlib.sha256(b"make four holes").hexdigest()
    holes = FeatureNode(
        id="mounting-holes-node",
        kind="solid.hole",
        parameters={"centers_mm": [[0, 0], [10, 0], [0, 10], [10, 10]]},
        provenance=ParametricProvenance(requirement_ids=("mounting-holes",)),
    )

    plan = BuildPlan(
        id="build-plan-holes",
        object_type="bracket",
        request_sha256=request_hash,
        nodes=(holes,),
        requested_features=(
            RequestedFeature(
                id="mounting-holes",
                description="four mounting holes",
                acceptable_kinds=("solid.hole",),
                minimum_count=4,
            ),
        ),
        checklist=(
            FeatureChecklistItem(
                id="mounting-holes",
                description="four mounting holes",
                requested=True,
                status="present",
                node_ids=(holes.id,),
            ),
        ),
    )

    assert plan.output_targets == ("step", "stl")
    assert plan.executable_node_ids == (holes.id,)
