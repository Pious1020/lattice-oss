from __future__ import annotations

import pytest

from agent_orchestrator.coordinator import _extract_requirements


_CAM_CAMERA_XFAIL = pytest.mark.xfail(
    strict=True,
    reason='"cam" matches "camera" as a substring and misclassifies the brief as manufacturing',
)
_MATE_MATERIAL_XFAIL = pytest.mark.xfail(
    strict=True,
    reason=(
        '"mate" matches "material" as a substring; interface precedence makes the '
        "explicit material branch unreachable"
    ),
)
_CAM_CAMSHAFT_XFAIL = pytest.mark.xfail(
    strict=True,
    reason='"cam" matches "camshaft" as a substring and misclassifies geometry as manufacturing',
)


@pytest.mark.parametrize(
    ("brief", "expected_kind"),
    [
        pytest.param(
            "bracket to hold a camera",
            "geometric",
            marks=_CAM_CAMERA_XFAIL,
            id="camera-is-not-cam-manufacturing",
        ),
        pytest.param(
            "the material must be stainless steel",
            "material",
            marks=_MATE_MATERIAL_XFAIL,
            id="material-is-not-mate-interface",
        ),
        pytest.param(
            "make it out of 6061 aluminum material",
            "material",
            marks=_MATE_MATERIAL_XFAIL,
            id="explicit-aluminum-material",
        ),
        pytest.param(
            "printed circuit board standoff",
            "manufacturing",
            id="printed-is-a-complete-manufacturing-word",
        ),
        pytest.param(
            "a camshaft lobe profile",
            "geometric",
            marks=_CAM_CAMSHAFT_XFAIL,
            id="camshaft-is-not-cam-manufacturing",
        ),
        pytest.param(
            "use a CAM toolpath setup",
            "manufacturing",
            id="standalone-cam-remains-manufacturing",
        ),
        pytest.param(
            "the connector interface must mate with the housing",
            "interface",
            id="explicit-interface-vocabulary",
        ),
        pytest.param(
            "mount a sensor on this bracket",
            "interface",
            id="explicit-mount-vocabulary",
        ),
        pytest.param(
            "use aluminum for the body",
            "material",
            id="material-name-without-material-noun",
        ),
        pytest.param(
            "machine the bracket from billet",
            "manufacturing",
            id="explicit-machining-vocabulary",
        ),
        pytest.param(
            "3D print the enclosure",
            "manufacturing",
            id="explicit-print-vocabulary",
        ),
        pytest.param(
            "support a 500 N load",
            "load",
            id="explicit-load-vocabulary",
        ),
        pytest.param(
            "transmit 20 N*m of torque",
            "load",
            id="explicit-torque-vocabulary",
        ),
        pytest.param(
            "keep the cost under twenty dollars",
            "cost",
            id="explicit-cost-vocabulary",
        ),
        pytest.param(
            "use a matte black finish",
            "aesthetic",
            id="explicit-finish-vocabulary",
        ),
        pytest.param(
            "make a simple rectangular block",
            "geometric",
            id="default-geometric-requirement",
        ),
    ],
)
def test_requirement_kind_uses_engineering_words_not_substrings(
    brief: str,
    expected_kind: str,
) -> None:
    requirements = _extract_requirements(brief, turn_id="turn-fixture", generation="gen-fixture")

    assert len(requirements) == 1
    assert requirements[0].kind == expected_kind
