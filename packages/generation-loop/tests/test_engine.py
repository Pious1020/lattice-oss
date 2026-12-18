from __future__ import annotations

import hashlib
import inspect
import json
import struct
from dataclasses import dataclass
from pathlib import Path

import pytest

from cad_runner.containment import ContainmentCapabilities
from cad_runner.runner import CadResult
from cad_runner.runtime_diagnostics import CADQUERY_EMPTY_BOOLEAN_OPERAND_ERROR_TYPE
from cad_runner.stl_verifier import StlVerificationError, verify_stl_mesh
from model_router.clients.zai_client import ZAIModel
from recipe_library import RecipeAdmissionGate

from generation_loop import (
    DimensionalAssertion,
    GenerationLoop,
    PartBrief,
    Verdict,
    generate_part,
)
from generation_loop.prompting import MAX_PRIOR_FAILURE_CHARS


SAFE_SOURCE = """import cadquery as cq


def build(params):
    width = float(params.get("width_mm", 10.0))
    depth = float(params.get("depth_mm", 20.0))
    thickness = float(params.get("thickness_mm", 3.0))
    return cq.Workplane("XY").box(width, depth, thickness)
"""


class CannedModel:
    model_id = "canned-glm"

    def __init__(self, responses: list[str]) -> None:
        self.responses = responses
        self.prompts: list[str] = []

    def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
        self.prompts.append(prompt)
        return self.responses.pop(0), 100, 50


class FourTupleCannedModel(CannedModel):
    def complete(
        self, prompt: str, max_tokens: int = 2048
    ) -> tuple[str, int, int, int]:
        self.prompts.append(prompt)
        return self.responses.pop(0), 100, 50, 0


class GovernedCannedModel(CannedModel):
    governed_generated_authoring_version = 1
    exact_source_output = True


class RetainedFailureModel:
    model_id = "failed-authoring-fixture"

    def complete(self, _prompt: str, max_tokens: int = 2048):
        error = RuntimeError("strict authoring protocol rejected the response")
        error.model_output = "```json\n{\"invalid\":true}\n```"
        raise error


def strong_capabilities() -> ContainmentCapabilities:
    return ContainmentCapabilities(
        platform="TestOS",
        backend="test-strong",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=True,
        process_limit_enforced=True,
        strong_untrusted=True,
    )


@dataclass(frozen=True)
class MeshFacts:
    def as_metadata(self) -> dict[str, object]:
        return {
            "format": "binary",
            "manifold_edge_count": 18,
            "triangle_count": 12,
            "volume_delta_fraction": 0.0,
            "volume_mm3": 600.0,
        }


class Harness:
    def __init__(
        self,
        *,
        bbox: tuple[float, float, float] = (10.0, 20.0, 3.0),
        expected_trust_mode: str = "untrusted_recipe",
    ) -> None:
        self.bbox = bbox
        self.expected_trust_mode = expected_trust_mode
        self.runner_calls: list[dict] = []
        self.reference_calls: list[dict] = []

    def runner(self, script, params, out_dir, **kwargs) -> CadResult:
        self.runner_calls.append(
            {"script": script, "params": params, "out_dir": out_dir, **kwargs}
        )
        assert kwargs["trust_mode"] == self.expected_trust_mode
        assert Path(script).read_text(encoding="utf-8") == SAFE_SOURCE
        output = Path(out_dir)
        step = output / "part.step"
        stl = output / "part.stl"
        step.write_bytes(
            b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
        )
        stl.write_bytes(b"retained fake STL; verified by injected hermetic verifier")
        return CadResult(
            status="ok",
            facts={
                "exports": {"step": str(step), "stl": str(stl)},
                "hole_probes": [],
                "is_valid": True,
                "min_wall_mm_est": 3.0,
                "solid_count": 1,
                "volume_mm3": 600.0,
            },
            containment_backend="test-contained-build",
        )

    def reference(self, step_path, **kwargs) -> CadResult:
        self.reference_calls.append({"step_path": step_path, **kwargs})
        data = Path(step_path).read_bytes()
        assert hashlib.sha256(data).hexdigest() == kwargs["expected_sha256"]
        assert len(data) == kwargs["expected_size_bytes"]
        x, y, z = self.bbox
        return CadResult(
            status="ok",
            facts={
                "artifact_id": kwargs["artifact_id"],
                "bbox_mm": {"min": [-x / 2, -y / 2, -z / 2], "max": [x / 2, y / 2, z / 2]},
                "body_id": f"body:{kwargs['artifact_id']}:solid:0",
                "center_of_mass_mm": [0.0, 0.0, 0.0],
                "coordinate_convention": "right-handed-z-up",
                "is_valid": True,
                "kind": "reference_step_geometry",
                "length_unit": "mm",
                "pose": {
                    "rotation_quat_wxyz": list(kwargs["rotation_quat_wxyz"]),
                    "translation_mm": list(kwargs["translation_mm"]),
                },
                "posed_export": None,
                "solid_count": 1,
                "source_datum_id": kwargs["source_datum_id"],
                "source_sha256": kwargs["expected_sha256"],
                "source_size_bytes": kwargs["expected_size_bytes"],
                "target_frame_id": kwargs["target_frame_id"],
                "transform_id": kwargs["transform_id"],
                "volume_mm3": 600.0,
            },
            containment_backend="test-contained-measurement",
        )


def brief(tmp_path: Path) -> PartBrief:
    return PartBrief(
        brief_id="test-plate",
        title="Test plate",
        category="adapter_plate",
        description="Hermetic rectangular plate brief.",
        parameters={"width_mm": 10.0, "depth_mm": 20.0, "thickness_mm": 3.0},
        assertions=(
            DimensionalAssertion("bbox_size_x_mm", "within", 10.0, 0.01),
            DimensionalAssertion("bbox_size_y_mm", "within", 20.0, 0.01),
            DimensionalAssertion("bbox_size_z_mm", "within", 3.0, 0.01),
        ),
        process="machined",
        output_root=tmp_path / "runs",
        recipe_db_path=tmp_path / "recipes.db",
    )


def engine(
    model: CannedModel,
    harness: Harness,
    *,
    stl_verifier=None,
    trust_mode="untrusted_recipe",
    admit_survivors=True,
) -> GenerationLoop:
    return GenerationLoop(
        model=model,
        runner=harness.runner,
        reference_runner=harness.reference,
        stl_verifier=stl_verifier or (lambda *_args, **_kwargs: MeshFacts()),
        rule_evaluator=lambda _facts: [],
        admission_gate=RecipeAdmissionGate(capability_detector=strong_capabilities),
        few_shots=(("one", SAFE_SOURCE), ("two", SAFE_SOURCE), ("three", SAFE_SOURCE)),
        trust_mode=trust_mode,
        admit_survivors=admit_survivors,
    )


def _no_assertion_brief_kwargs() -> dict[str, object]:
    return {
        "brief_id": "generated-part",
        "title": "Free-form generated part",
        "category": "generated_cad",
        "description": "A free-form brief with no stated overall envelope.",
        "parameters": {},
    }


def test_part_brief_allows_empty_assertions_only_when_opted_in() -> None:
    brief = PartBrief(
        **_no_assertion_brief_kwargs(),
        assertions=(),
        allow_no_assertions=True,
    )
    assert brief.assertions == ()
    assert brief.allow_no_assertions is True

    with pytest.raises(ValueError, match="at least one dimensional assertion"):
        PartBrief(**_no_assertion_brief_kwargs(), assertions=())


@pytest.mark.parametrize("coercible_value", ["false", "true", 0, 1, None, [], {}])
def test_allow_no_assertions_mapping_requires_a_boolean(
    coercible_value: object,
) -> None:
    payload = {
        **_no_assertion_brief_kwargs(),
        "assertions": [
            {
                "expected": 1.0,
                "fact": "volume_mm3",
                "operator": "minimum",
                "tolerance": 0.0,
            }
        ],
        "allow_no_assertions": coercible_value,
    }

    with pytest.raises(ValueError, match="allow_no_assertions must be boolean"):
        PartBrief.from_mapping(payload)


def test_missing_allow_no_assertions_mapping_defaults_to_false() -> None:
    brief = PartBrief.from_mapping(
        {
            **_no_assertion_brief_kwargs(),
            "assertions": [
                {
                    "expected": 1.0,
                    "fact": "volume_mm3",
                    "operator": "minimum",
                    "tolerance": 0.0,
                }
            ],
        }
    )

    assert brief.allow_no_assertions is False


def test_allow_no_assertions_is_bound_to_spec_and_brief_hash() -> None:
    common = {
        **_no_assertion_brief_kwargs(),
        "assertions": (DimensionalAssertion("volume_mm3", "minimum", 1.0),),
    }
    default = PartBrief(**common)
    flagged = PartBrief(**common, allow_no_assertions=True)

    assert "allow_no_assertions" not in default.spec_dict()
    assert flagged.spec_dict()["allow_no_assertions"] is True
    assert default.spec_dict() != flagged.spec_dict()
    assert default.brief_hash != flagged.brief_hash


def test_allow_no_assertions_round_trip_preserves_waived_behavior() -> None:
    brief = PartBrief(
        **_no_assertion_brief_kwargs(),
        assertions=(),
        allow_no_assertions=True,
    )

    restored = PartBrief.from_mapping(brief.spec_dict())

    assert restored.allow_no_assertions is True
    assert restored.assertions == ()
    assert restored.spec_dict() == brief.spec_dict()
    assert restored.brief_hash == brief.brief_hash


def test_public_api_has_required_one_argument_signature() -> None:
    signature = inspect.signature(generate_part)
    assert list(signature.parameters) == ["part_brief"]
    assert signature.return_annotation == "PartResult"


def test_live_model_path_is_router_governed_and_disables_thinking(
    monkeypatch, tmp_path: Path
) -> None:
    requests = []

    def transport(request):
        requests.append(request)
        return {
            "choices": [{"message": {"content": SAFE_SOURCE}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        }

    monkeypatch.setenv("ZAI_API_KEY", "test-key")
    monkeypatch.setenv("LATTICE_MODEL_GOVERNANCE_DIR", str(tmp_path / "governance"))
    monkeypatch.delenv("LATTICE_GENERATION_MODEL", raising=False)
    monkeypatch.setattr(ZAIModel, "_http_transport", staticmethod(transport))

    loop = GenerationLoop.from_environment()
    assert loop._model.complete("source prompt", max_tokens=321) == (SAFE_SOURCE, 10, 20)
    body = json.loads(requests[0]["body"])
    assert body["model"] == "glm-5.2"
    assert body["max_tokens"] == 321
    assert body["thinking"] == {"type": "disabled"}
    assert loop._model.router.ledger.spent_usd > 0
    audit = loop._model.router.audit.path.read_text(encoding="utf-8")
    assert '"event":"started"' in audit
    assert '"event":"succeeded"' in audit
    assert "source prompt" not in audit
    assert "test-key" not in audit


def test_pass_retains_evidence_without_self_admission(tmp_path: Path) -> None:
    model = CannedModel([f"```python\n{SAFE_SOURCE}```"])
    harness = Harness()

    # This fixture proves the generation loop's contained build and measurement
    # path. It does not provide the independently recomputable v2 verification
    # report required for survivor admission, so it must not request admission.
    result = engine(model, harness, admit_survivors=False).generate_part(brief(tmp_path))

    assert result.verdict is Verdict.PASS
    assert result.attempt_count == 1
    assert result.step_path is not None and result.step_path.is_file()
    assert result.stl_path is not None and result.stl_path.is_file()
    assert result.recipe_id is None
    assert (result.run_dir / "result.json").is_file()
    assert result.step_path == result.run_dir / "artifacts" / "part.step"
    assert result.stl_path == result.run_dir / "artifacts" / "part.stl"
    assert (result.run_dir / "attempts" / "attempt-01" / "response.txt").is_file()
    assert not (result.run_dir / "proof").exists()
    assert harness.runner_calls[0]["trust_mode"] == "untrusted_recipe"
    assert len(harness.reference_calls) == 1
    assert result.evidence["model_usage"] == [
        {
            "attempt": 1,
            "input_tokens": 100,
            "model_id": "canned-glm",
            "output_tokens": 50,
            "purpose": "cad_generation",
        }
    ]


def test_generation_authoring_accepts_four_tuple_completion(tmp_path: Path) -> None:
    model = FourTupleCannedModel([f"```python\n{SAFE_SOURCE}```"])
    harness = Harness()

    result = engine(model, harness, admit_survivors=False).generate_part(brief(tmp_path))

    assert result.verdict is Verdict.PASS
    assert result.attempt_count == 1
    assert result.evidence["model_usage"] == [
        {
            "attempt": 1,
            "input_tokens": 100,
            "model_id": "canned-glm",
            "output_tokens": 50,
            "purpose": "cad_generation",
        }
    ]


def test_same_engine_can_generate_same_brief_sequentially(tmp_path: Path) -> None:
    model = CannedModel([SAFE_SOURCE, SAFE_SOURCE])
    harness = Harness()
    loop = engine(model, harness, admit_survivors=False)
    part_brief = brief(tmp_path)

    first = loop.generate_part(part_brief)
    second = loop.generate_part(part_brief)

    assert first.verdict is second.verdict is Verdict.PASS
    assert first.recipe_id is second.recipe_id is None
    assert first.run_dir != second.run_dir
    assert not (first.run_dir / "proof").exists()
    assert not (second.run_dir / "proof").exists()
    assert len(harness.runner_calls) == 2


def test_policy_rejection_is_fed_back_and_retried(tmp_path: Path) -> None:
    unsafe = "import os\n\n\ndef build(params):\n    return params\n"
    model = CannedModel([unsafe, SAFE_SOURCE])
    harness = Harness()

    result = engine(model, harness, admit_survivors=False).generate_part(
        brief(tmp_path)
    )

    assert result.verdict is Verdict.PASS
    assert result.attempt_count == 2
    assert "Never call `.val()`" in model.prompts[0]
    assert "POLICY ERROR:" in model.prompts[1]
    assert "import_not_allowed" in model.prompts[1]
    first_attempt = result.run_dir / "attempts" / "attempt-01"
    assert first_attempt.joinpath("recipe.py").read_text(encoding="utf-8") == unsafe
    assert len(harness.runner_calls) == 1
    assert [item["attempt"] for item in result.evidence["model_usage"]] == [1, 2]


def test_policy_budget_extends_only_while_repairs_converge(tmp_path: Path) -> None:
    dynamic_add = '''import cadquery as cq


def build(params):
    blade = cq.Workplane("XY").box(1, 1, 1)
    blades = cq.Workplane("XY")
    for i in range(2):
        blades = blades.add(blade)
    return blades
'''
    starred_union = '''import cadquery as cq


def build(params):
    blade = cq.Workplane("XY").box(1, 1, 1)
    blade_solids = [blade for i in range(2)]
    return cq.Workplane("XY").union(*blade_solids)
'''
    capability_iterator = '''import cadquery as cq


def build(params):
    blade = cq.Workplane("XY").box(1, 1, 1)
    blade_solids = [blade for i in range(2)]
    blades = cq.Workplane("XY")
    for solid in blade_solids:
        blades = blades.union(solid)
    return blades
'''
    model = CannedModel(
        [dynamic_add, starred_union, capability_iterator, SAFE_SOURCE]
    )
    harness = Harness()

    result = engine(model, harness, admit_survivors=False).generate_part(brief(tmp_path))

    assert result.verdict is Verdict.PASS
    assert result.attempt_count == 4
    assert [
        item.get("policy_error_code") for item in result.evidence["attempts"][:3]
    ] == [
        "dynamic_access_not_allowed",
        "implicit_protocol_not_allowed",
        "implicit_protocol_not_allowed",
    ]
    assert result.evidence["policy_budget_extensions"] == [
        {
            "after_attempt": 3,
            "reason": (
                "three consecutive attempts changed source and advanced to distinct "
                "policy diagnostics"
            ),
        }
    ]
    assert "dynamic_access_not_allowed" in model.prompts[1]
    assert "starred iteration" in model.prompts[2]
    assert "used as iterators" in model.prompts[3]
    assert len(harness.runner_calls) == 1


def test_policy_budget_does_not_extend_an_oscillating_repair(tmp_path: Path) -> None:
    first = '''import cadquery as cq


def build(params):
    blade = cq.Workplane("XY").box(1, 1, 1)
    blades = cq.Workplane("XY")
    for i in range(2):
        blades = blades.add(blade)
    return blades
'''
    second = '''import cadquery as cq


def build(params):
    blade = cq.Workplane("XY").box(1, 1, 1)
    blade_solids = [blade for i in range(2)]
    return cq.Workplane("XY").union(*blade_solids)
'''
    model = CannedModel([first, second, first])
    harness = Harness()

    result = engine(model, harness).generate_part(brief(tmp_path))

    assert result.verdict is Verdict.FAIL
    assert result.attempt_count == 3
    assert result.evidence["policy_stop_reason"] == "repair_stalled_or_oscillating"
    assert "policy_budget_extensions" not in result.evidence
    assert "rejected all 3" in result.failure_reasons[0]
    assert harness.runner_calls == []


def test_generated_cad_trust_mode_is_forwarded_to_contained_runner(
    tmp_path: Path,
) -> None:
    with pytest.raises(TypeError, match="governed authoring protocol"):
        engine(
            CannedModel([SAFE_SOURCE]),
            Harness(expected_trust_mode="generated_cad"),
            trust_mode="generated_cad",
        )

    model = GovernedCannedModel([SAFE_SOURCE])
    harness = Harness(expected_trust_mode="generated_cad")

    result = engine(
        model,
        harness,
        trust_mode="generated_cad",
        admit_survivors=False,
    ).generate_part(brief(tmp_path))

    assert result.verdict is Verdict.PASS
    assert harness.runner_calls[0]["trust_mode"] == "generated_cad"
    assert result.evidence["containment_backend"] == "test-contained-build"


def test_generated_cad_mode_keeps_strict_source_policy(tmp_path: Path) -> None:
    unsafe = "import os\n\n\ndef build(params):\n    return params\n"
    model = GovernedCannedModel([unsafe, unsafe, unsafe])
    harness = Harness(expected_trust_mode="generated_cad")

    result = engine(model, harness, trust_mode="generated_cad").generate_part(
        brief(tmp_path)
    )

    assert result.verdict is Verdict.FAIL
    assert result.attempt_count == 3
    assert harness.runner_calls == []


def test_automatic_recipe_admission_can_be_disabled(tmp_path: Path) -> None:
    model = CannedModel([SAFE_SOURCE])
    harness = Harness()

    result = engine(model, harness, admit_survivors=False).generate_part(brief(tmp_path))

    assert result.verdict is Verdict.PASS
    assert result.recipe_id is None
    assert not (tmp_path / "recipes.db").exists()
    admission = json.loads(
        (result.run_dir / "admission.json").read_text(encoding="utf-8")
    )
    assert admission == {
        "admitted": False,
        "reason": "automatic survivor admission disabled by caller",
        "skipped": True,
    }


def test_prior_failure_is_inert_and_character_bounded(tmp_path: Path) -> None:
    model = CannedModel([SAFE_SOURCE])
    harness = Harness()
    bounded = "bad dimensions\n" + ("é" * (MAX_PRIOR_FAILURE_CHARS - 15))

    result = engine(model, harness, admit_survivors=False).generate_part(
        brief(tmp_path), prior_failure=bounded
    )

    assert result.verdict is Verdict.PASS
    prompt = model.prompts[0]
    assert "PRIOR FAILURE DIAGNOSTIC:" in prompt
    assert "bad dimensions\\n" in prompt
    feedback_evidence = result.evidence["prior_failure"]
    assert feedback_evidence["characters"] == MAX_PRIOR_FAILURE_CHARS
    assert len(feedback_evidence["sha256"]) == 64


def test_failed_governed_output_is_retained_for_protocol_diagnosis(
    tmp_path: Path,
) -> None:
    model = RetainedFailureModel()
    result = engine(model, Harness(), admit_survivors=False).generate_part(
        brief(tmp_path)
    )

    response_path = result.run_dir / "attempts" / "attempt-01" / "response.txt"
    expected = "```json\n{\"invalid\":true}\n```"
    assert result.verdict is Verdict.FAIL
    assert response_path.read_text(encoding="utf-8") == expected
    attempt = result.evidence["attempts"][0]
    assert attempt["model_output_retained"] is True
    assert attempt["model_output_sha256"] == hashlib.sha256(
        expected.encode("utf-8")
    ).hexdigest()


def test_invalid_prior_failure_is_rejected_before_model_or_filesystem_work(
    tmp_path: Path,
) -> None:
    model = CannedModel([SAFE_SOURCE])
    harness = Harness()
    loop = engine(model, harness, admit_survivors=False)
    part_brief = brief(tmp_path)

    for invalid in ("contains\x00nul", "x" * (MAX_PRIOR_FAILURE_CHARS + 1)):
        try:
            loop.generate_part(part_brief, prior_failure=invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid prior failure was accepted")

    assert model.prompts == []
    assert harness.runner_calls == []
    assert not part_brief.output_root.exists()


def test_three_policy_failures_stop_before_execution(tmp_path: Path) -> None:
    model = CannedModel(["not python", "still not python", "also not python"])
    harness = Harness()

    result = engine(model, harness).generate_part(brief(tmp_path))

    assert result.verdict is Verdict.FAIL
    assert result.attempt_count == 3
    assert "rejected all 3" in result.failure_reasons[0]
    assert harness.runner_calls == []
    assert harness.reference_calls == []


def test_dimensional_miss_is_repairable_and_not_admitted(tmp_path: Path) -> None:
    model = CannedModel([SAFE_SOURCE])
    harness = Harness(bbox=(12.0, 20.0, 3.0))

    result = engine(model, harness).generate_part(brief(tmp_path))

    assert result.verdict is Verdict.REPAIRABLE
    assert any("bbox_size_x_mm" in reason for reason in result.failure_reasons)
    assert result.recipe_id is None
    assert not (result.run_dir / "admission.json").exists()


@pytest.mark.parametrize(
    ("error_type", "expected_verdict"),
    [
        (CADQUERY_EMPTY_BOOLEAN_OPERAND_ERROR_TYPE, Verdict.REPAIRABLE),
        ("ValueError", Verdict.FAIL),
    ],
)
def test_only_diagnosed_empty_boolean_execution_failure_enters_repair_loop(
    tmp_path: Path,
    error_type: str,
    expected_verdict: Verdict,
) -> None:
    model = CannedModel([SAFE_SOURCE])
    harness = Harness()
    diagnostic = (
        "CadQuery empty Boolean operand at script.py:7:22: call `.union(fins)` "
        "received a Workplane containing zero solids. Repair: initialize from the "
        "first generated solid, then union subsequent solids."
    )

    def reject_build(script, params, out_dir, **kwargs) -> CadResult:
        harness.runner_calls.append(
            {"script": script, "params": params, "out_dir": out_dir, **kwargs}
        )
        return CadResult(
            status="exec_error",
            error_type=error_type,
            error=diagnostic,
            containment_backend="test-contained-build",
        )

    harness.runner = reject_build  # type: ignore[method-assign]
    result = engine(model, harness).generate_part(brief(tmp_path))

    assert result.verdict is expected_verdict
    assert "script.py:7:22" in result.failure_reasons[0]
    assert "initialize from the first generated solid" in result.failure_reasons[0]
    assert result.recipe_id is None
    assert not (result.run_dir / "admission.json").exists()


def test_non_watertight_stl_is_a_hard_failure(tmp_path: Path) -> None:
    model = CannedModel([SAFE_SOURCE])
    harness = Harness()

    def reject_mesh(*_args, **_kwargs):
        raise StlVerificationError("mesh is open")

    result = engine(model, harness, stl_verifier=reject_mesh).generate_part(brief(tmp_path))

    assert result.verdict is Verdict.FAIL
    assert any("watertight" in reason for reason in result.failure_reasons)
    assert result.recipe_id is None


def test_non_manifold_stl_feedback_reaches_repair_with_geometric_location(
    tmp_path: Path,
) -> None:
    model = CannedModel([SAFE_SOURCE])
    harness = Harness()

    def reject_non_manifold(path: Path, **kwargs):
        vertices = (
            ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
            ((1.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, -1.0, 0.0)),
            ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
        )
        records = [
            struct.pack(
                "<12fH",
                0.0,
                0.0,
                1.0,
                *(coordinate for vertex in triangle for coordinate in vertex),
                0,
            )
            for triangle in vertices
        ]
        Path(path).write_bytes(b"\0" * 80 + struct.pack("<I", len(records)) + b"".join(records))
        return verify_stl_mesh(path, **kwargs)

    result = engine(model, harness, stl_verifier=reject_non_manifold).generate_part(
        brief(tmp_path)
    )

    assert result.verdict is Verdict.REPAIRABLE
    feedback = "\n".join(result.failure_reasons)
    assert "StlNonManifoldEdgeError" in feedback
    assert "from (0,0,0) to (1,0,0)" in feedback
    assert "incident triangle count=3" in feedback
    assert "Likely tangent or coincident Boolean contact" in feedback
    assert "overlap by positive volume" in feedback
    assert result.recipe_id is None


def test_generated_cad_guidance_is_injected_only_in_generated_mode(tmp_path: Path) -> None:
    from generation_loop.prompting import (
        GENERATED_CAD_GUIDANCE,
        build_generation_prompt,
    )

    part = brief(tmp_path)
    plain = build_generation_prompt(part, ())
    guided = build_generation_prompt(part, (), extra_guidance=GENERATED_CAD_GUIDANCE)

    # Tooth construction stays single-profile, while bounded swept vanes get
    # a distinct finite-thickness, batched main/splitter construction.
    assert "GENERATED-CAD CONSTRUCTION RULES" not in plain
    assert "GENERATED-CAD CONSTRUCTION RULES" in guided
    assert "polyline" in guided and "extrude it ONCE" in guided
    assert "do NOT use polarArray() for teeth" in guided
    assert "Vanes and impeller blades are NOT gear teeth" in guided
    assert "Every blade" in guided and "CLOSED finite-width polygon" in guided
    assert "blade_t >= 3.0 mm" in guided
    assert "splitter_root_r > main_root_r" in guided
    assert "theta(r) = tip_theta +" in guided
    assert "blade_count = main_count + splitter_count  # MUST be <= 32" in guided
    assert "blades = blades.add(blade)" in guided
    assert "ONE\n  result.union(blades)" in guided
    assert "circle(outer_r-shroud_t)" in guided
    assert ".box(4.0, 4.0, blade_height" in guided
    assert "extrude(..., twist=...)" in guided
    assert "twistExtrude(distance, angleDegrees)" in guided
    assert "axial twist is NOT radial planform" in guided
    assert "circle(outer_r).extrude(plate_t)" in guided
    assert "part_z_max-part_z_min+2*bore_margin" in guided
    assert "unbored hub after the final bore" in guided
    assert "LATTICE_CONSTRUCTION_WITNESSES_V1" in guided
    assert "swept_centerline" in guided
    assert "analytic_gear_flank_pitch_cylinder" in guided
    assert "spiral_centerline_throat_section" in guided
    assert "SWEPT RUNNERS / MANIFOLDS" in guided
    assert "SPIRAL / VOLUTE PASSAGES" in guided
    assert "ANALYTIC INVOLUTE GEAR" in guided
    assert "pitch_roll = math.tan(alpha_t)" in guided
    assert ".twistExtrude(face_width, twist_deg)" in guided
    assert "optional locators, never results" in guided.lower()
    normalized_guidance = " ".join(guided.split())
    assert "must contain 1 through 128 witness objects" in normalized_guidance
    assert '`{"witnesses":[]}` is malformed' in normalized_guidance
    assert (
        "emitted honestly, omit the marked docstring entirely and begin with the imports"
        in normalized_guidance
    )
    assert "optional `import math`" in guided
    assert "across_corners = F*2/sqrt(3)" in guided
    # The base prompt contract is preserved.
    assert "one watertight solid" in guided


def test_stated_envelope_is_bound_in_the_prompt_text(tmp_path: Path) -> None:
    """The envelope must be an explained requirement, not an unlabelled JSON key."""

    from generation_loop.prompting import build_generation_prompt

    prompt = build_generation_prompt(brief(tmp_path), ())

    assert "OVERALL ENVELOPE" in prompt
    # Every stated axis, its expected size and its tolerance, from the brief.
    assert "X: 10 mm, tolerance +/- 0.01 mm" in prompt
    assert "Y: 20 mm, tolerance +/- 0.01 mm" in prompt
    assert "Z: 3 mm, tolerance +/- 0.01 mm" in prompt
    normalized = " ".join(prompt.split())
    # What is measured, and on what.
    assert "measured on the single solid you return" in normalized
    assert "after every union, cut, rotate and translate" in normalized
    # The measured dominant authoring error, named.
    assert "Every protruding feature is INSIDE these numbers" in normalized
    assert (
        "Sizing the main body to the stated envelope and then adding a feature "
        "outboard of it" in normalized
    )
    assert "measured_extent_mm" in normalized
    # The measured frame-mixing mechanism behind the 180 mm / 135 mm overruns.
    assert "Put EVERY solid you union or cut in ONE frame" in normalized
    assert (
        "`centered=False` moves the WHOLE solid into the positive octant on all "
        "three axes" in normalized
    )
    # No part-specific or domain-specific content may enter this directive.
    from generation_loop.prompting import build_envelope_directive

    directive = build_envelope_directive(brief(tmp_path)).casefold()
    for banned in ("barrel", "piston", "impeller", "gearbox", "engine", "bore"):
        assert banned not in directive


def test_envelope_directive_is_absent_without_a_stated_envelope(tmp_path: Path) -> None:
    """A structurally-only brief must not be told about an envelope it lacks."""

    from generation_loop.prompting import build_generation_prompt
    from generation_loop.models import PartBrief

    structural = PartBrief(
        brief_id="test-structural",
        title="Structural only",
        category="generated_cad",
        description="A part with no stated overall envelope.",
        parameters={},
        assertions=(),
        allow_no_assertions=True,
        output_root=tmp_path / "runs",
        recipe_db_path=tmp_path / "recipes.db",
    )

    assert "OVERALL ENVELOPE" not in build_generation_prompt(structural, ())
