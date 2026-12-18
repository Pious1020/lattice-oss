from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import agent_orchestrator.cad_verification as cad_verification
from agent_orchestrator.cad_verification import (
    VerificationContractError,
    derive_verification_requirements,
    structural_floor_covers_request,
)
from agent_orchestrator.coordinator import AssistantCoordinator, _routes_to_full_plan
from agent_orchestrator.full_plan import (
    extract_quantitative_claims,
    extract_requested_features,
)
from agent_orchestrator.tool_discovery import CapabilityRegistry, ProviderDescriptor


_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
def _registry() -> CapabilityRegistry:
    return CapabilityRegistry(
        [
            ProviderDescriptor(
                protocol_version=1,
                provider_id="provider.fixture",
                tool_id="fixture.read",
                version="1.0.0",
                description="Fixture descriptor used only for coordinator construction.",
                input_schema=_SCHEMA,
                output_schema=_SCHEMA,
                category="inspection",
                risk_class="low",
                required_containment="none",
                required_capabilities=(),
                produced_artifact_types=(),
                required_evidence=(),
                timeout_seconds=1,
                cancellation_behavior="cooperative",
            )
        ]
    )


class _Runtime:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the full-plan route must not use capability execution")


class _Router:
    def call_tool_turn(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the full-plan route must not use capability planning")


class _Authorer:
    def author(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the taxonomy fixture replaces full-plan authoring")


class _Executor:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the taxonomy fixture replaces full-plan execution")


class _WholePartPassCoordinator(AssistantCoordinator):
    """Model the false-green boundary without model or CAD execution."""

    def __init__(self, state_root: Path) -> None:
        super().__init__(
            state_root,
            registry=_registry(),
            runtime=_Runtime(),
            router=_Router(),
            build_plan_authorer=_Authorer(),
            build_plan_executor=_Executor(),
            max_repair_attempts=0,
        )
        self.full_plan_requests: list[str] = []

    def _continue_full_plan_turn(
        self,
        turn_id: str,
        _settings: object,
        _cancellation: object,
    ):
        brief = self._user_turn(turn_id).content
        self.full_plan_requests.append(brief)
        object_type, features = extract_requested_features(brief)
        collapsed_to_whole_part = object_type == "generic_part" and [
            feature.id for feature in features
        ] == ["whole-part-solid"]
        try:
            requirements = derive_verification_requirements(
                build_plan={"requested_features": list(features)},
                request=brief,
                allow_structural_only=True,
            )
        except VerificationContractError as exc:
            return self._finalize(turn_id, "unsupported", str(exc))
        return self._finalize(
            turn_id,
            (
                "completed"
                if collapsed_to_whole_part and requirements.required_checks
                else "unsupported"
            ),
            "The brief did not establish a covered generic structural floor.",
        )


@pytest.mark.parametrize(
    "brief",
    [
        pytest.param("make me a plane engine", id="plane-engine"),
        pytest.param("make me a turbine", id="turbine"),
        pytest.param("make me an impeller", id="impeller"),
        pytest.param("make me a pulley", id="pulley"),
    ],
)
def test_unknown_nonquantitative_head_noun_cannot_pass_as_whole_part_solid(
    tmp_path: Path,
    brief: str,
) -> None:
    assert _routes_to_full_plan(brief, has_existing_document=False)
    assert extract_quantitative_claims(brief) == ()
    coordinator = _WholePartPassCoordinator(tmp_path / "coordinator")

    outcome = coordinator.start_turn(brief)

    assert outcome.status != "completed", (
        "An unknown nonquantitative head noun must be classified as a taxonomy gap; "
        "one generic whole-part solid is not evidence that the requested object was built."
    )


@pytest.mark.parametrize(
    ("brief", "expected_check_id"),
    [
        ("a rectangular mounting plate", "artifact_integrity"),
        (
            "Create a rectangular mounting plate with an overall envelope of "
            "100 x 60 x 6 mm.",
            "overall_envelope",
        ),
    ],
)
def test_recognized_plate_floor_never_consults_unknown_noun_predicate(
    monkeypatch: pytest.MonkeyPatch,
    brief: str,
    expected_check_id: str,
) -> None:
    object_type, features = extract_requested_features(brief)
    assert object_type == "plate"
    assert [feature.id for feature in features] == ["plate-body"]

    def unexpected_call(_request: str) -> bool:
        raise AssertionError("recognized feature floor consulted generic noun predicate")

    monkeypatch.setattr(
        cad_verification,
        "structural_floor_covers_request",
        unexpected_call,
    )
    requirements = derive_verification_requirements(
        build_plan={"requested_features": list(features)},
        request=brief,
        allow_structural_only=True,
    )

    assert requirements.required_feature_ids == ("plate-body",)
    assert requirements.required_check_ids == (expected_check_id,)


@pytest.mark.parametrize(
    "brief",
    [
        "make me a simple rectangular block",
        "Create a smooth abstract solid.",
        "make me a simple plate",
    ],
)
def test_generic_geometry_is_covered_by_structural_floor(brief: str) -> None:
    assert structural_floor_covers_request(brief)


def test_simple_block_can_use_the_generic_whole_part_solid_floor(tmp_path: Path) -> None:
    brief = "make me a simple rectangular block"
    assert _routes_to_full_plan(brief, has_existing_document=False)
    assert extract_quantitative_claims(brief) == ()
    coordinator = _WholePartPassCoordinator(tmp_path / "coordinator")

    outcome = coordinator.start_turn(brief)

    assert outcome.status == "completed", outcome.message
    assert coordinator.full_plan_requests == [brief]
