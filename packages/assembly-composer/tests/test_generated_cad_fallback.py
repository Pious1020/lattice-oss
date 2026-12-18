from __future__ import annotations

import hashlib
import json
from pathlib import Path

from cad_runner import CadResult
from design_planner import DesignPlan
from design_planner.prompts import FEW_SHOT_PLANS
from design_state import ArtifactEvidenceRef, StateStore, ValidationResult
from engineering_workspaces.artifacts import (
    ArtifactBatchItem,
    ContentAddressedArtifactStore,
)

from assembly_composer import AssemblyComposer
from assembly_composer.composer import generate_part_with_generated_cad
from assembly_composer.generated_cad import generate_part_with_generated_cad as adapt_generated_cad


def _plan() -> DesignPlan:
    payload = json.loads(json.dumps(FEW_SHOT_PLANS[2]["response"]["plan"]))
    payload["brief"]["text"] = "unrecipe'd generated-CAD headphone stand"
    return DesignPlan.model_validate(payload)


def _facts(brief) -> dict[str, object]:
    dimensions = [
        next(
            assertion.expected
            for assertion in brief.assertions
            if assertion.fact == f"bbox_size_{axis}_mm"
        )
        for axis in "xyz"
    ]
    return {
        "bbox_mm": {"min": [0.0, 0.0, 0.0], "max": dimensions},
        "bbox_size_x_mm": dimensions[0],
        "bbox_size_y_mm": dimensions[1],
        "bbox_size_z_mm": dimensions[2],
        "fastener_clearance_holes": [],
        "hole_probes": [],
        "is_valid": True,
        "minimum_wall_mm": 2.4,
        "process": "FDM",
        "solid_count": 1,
        "stl_mesh": {"manifold_edge_count": 18, "triangle_count": 12},
        "volume_mm3": dimensions[0] * dimensions[1] * dimensions[2],
    }


class _FakeGeneratedCadExecutor:
    def __init__(self, brief, store: ContentAddressedArtifactStore) -> None:
        self.brief = brief
        self.store = store
        self.calls: list[dict[str, object]] = []

    def execute(
        self,
        payload,
        *,
        generation,
        execution_id,
        prior_failure,
        deadline,
    ):
        self.calls.append(
            {
                "deadline": deadline,
                "execution_id": execution_id,
                "generation": generation,
                "payload": payload,
                "prior_failure": prior_failure,
            }
        )
        source = (
            "import cadquery as cq\n\n"
            "def build(params):\n"
            '    return cq.Workplane("XY").box(10, 10, 10)\n'
        ).encode()
        step = (
            b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
            b"ENDSEC;\nEND-ISO-10303-21;\n"
        )
        stl = b"verified watertight generated CAD mesh"
        record = json.dumps(
            {
                "artifact_sha256": hashlib.sha256(step).hexdigest(),
                "contract_version": "lattice.construction-record/fixture",
                "source_sha256": hashlib.sha256(source).hexdigest(),
            },
            sort_keys=True,
        ).encode()
        witness = json.dumps(
            {
                "construction_record_sha256": hashlib.sha256(record).hexdigest(),
                "contract_version": "lattice.construction-witness/fixture",
                "step_sha256": hashlib.sha256(step).hexdigest(),
            },
            sort_keys=True,
        ).encode()
        verification_report = {
            "assertions": [
                {
                    "id": "fixture-incidence",
                    "method_class": "certified_by_replay_and_incidence",
                    "status": "verified_correct",
                }
            ],
            "status": "pass",
        }
        manifest = json.dumps(
            {
                "construction_record": {
                    "sha256": hashlib.sha256(record).hexdigest(),
                    "step_sha256": hashlib.sha256(step).hexdigest(),
                },
                "construction_witness": {
                    "sha256": hashlib.sha256(witness).hexdigest(),
                    "step_sha256": hashlib.sha256(step).hexdigest(),
                },
                "measured_facts": _facts(self.brief),
                "verification_report": verification_report,
                "verdict": "PASS",
            },
            sort_keys=True,
        ).encode()
        items = (
            ArtifactBatchItem("part_ir", "application/json", manifest, generation, ".json"),
            ArtifactBatchItem("script", "text/x-python", source, generation, ".py"),
            ArtifactBatchItem(
                "construction_record",
                "application/json",
                record,
                generation,
                ".json",
            ),
            ArtifactBatchItem(
                "construction_witness",
                "application/json",
                witness,
                generation,
                ".json",
            ),
            ArtifactBatchItem("step", "model/step", step, generation, ".step"),
            ArtifactBatchItem("stl", "model/stl", stl, generation, ".stl"),
        )
        refs = self.store.publish_batch(items)
        return {
            "artifacts": [ref.to_mapping() for ref in refs],
            "events": [],
            "output": {
                "artifact_count": len(refs),
                "execution_provenance": {
                    "canonical_state_sha256": "a" * 64,
                    "model_usage": [],
                    "request_sha256": payload["request_sha256"],
                    "source_sha256": hashlib.sha256(source).hexdigest(),
                    "workspace_root_sha256": "b" * 64,
                },
                "status": "success",
                "tool_id": "cad.generated_part",
                "verification_report": verification_report,
            },
        }


def _factory(executors: list[_FakeGeneratedCadExecutor]):
    def create(brief, root):
        store = ContentAddressedArtifactStore(root / "fake-published")
        executor = _FakeGeneratedCadExecutor(brief, store)
        executors.append(executor)
        return executor, store

    return create


def _interference(pairs, **_kwargs) -> CadResult:
    records = [
        {
            "body_pair": [pair["body_id_a"], pair["body_id_b"]],
            "common_volume_mm3": 0.0,
            "coordinate_convention": "right-handed-z-up",
            "length_unit": "mm",
            "pair": [pair["id_a"], pair["id_b"]],
            "source_sha256_pair": [
                hashlib.sha256(Path(pair["step_a"]).read_bytes()).hexdigest(),
                hashlib.sha256(Path(pair["step_b"]).read_bytes()).hexdigest(),
            ],
        }
        for pair in pairs
    ]
    return CadResult(
        status="ok",
        facts={
            "coordinate_convention": "right-handed-z-up",
            "interference": records,
            "kind": "interference_geometry",
            "length_unit": "mm",
        },
        containment_backend="fixture",
    )


def test_default_unrecipe_part_generator_is_generated_cad() -> None:
    composer = AssemblyComposer(recipe_selector=lambda _brief: None)
    assert composer._part_generator is generate_part_with_generated_cad


def test_generated_cad_adapter_preserves_record_witness_and_method_class(
    tmp_path: Path,
) -> None:
    brief = _plan().executable_part_briefs(
        output_root=tmp_path,
        recipe_db_path=tmp_path / "recipes.db",
    )[0]
    executors: list[_FakeGeneratedCadExecutor] = []

    result = adapt_generated_cad(
        brief,
        executor_factory=_factory(executors),
        max_attempts=1,
    )

    assert result.verdict.value == "PASS"
    assert result.evidence["method_class"] == "generated_cad_authoring"
    assert result.evidence["verification_method_classes"] == [
        "certified_by_replay_and_incidence"
    ]
    retained = result.evidence["generated_cad"]["retained_artifacts"]
    assert {"construction_record", "construction_witness", "part_ir", "script", "step", "stl"} <= set(retained)
    assert all(Path(item["path"]).is_file() for item in retained.values())
    assert len(executors) == 1 and len(executors[0].calls) == 1


def test_unrecipe_components_use_generated_cad_and_retain_evidence(
    tmp_path: Path,
) -> None:
    executors: list[_FakeGeneratedCadExecutor] = []

    def generate(brief):
        return adapt_generated_cad(
            brief,
            executor_factory=_factory(executors),
            max_attempts=1,
        )

    result = AssemblyComposer(
        recipe_selector=lambda _brief: None,
        part_generator=generate,
        interference_runner=_interference,
    ).compose(
        _plan(),
        run_id="generated-fallback",
        out_dir=tmp_path / "run",
        tier="mockup",
    )

    assert not result.passed and result.partial
    assert len(executors) == len(result.parts) == 2
    assert all(part.status == "generated" for part in result.parts)
    assert all(part.method_class == "generated_cad_authoring" for part in result.parts)

    state = StateStore(result.run_dir / "state")
    entities = state.verify_generation(result.generation)
    artifacts = [entity for entity in entities if getattr(entity, "type", None) == "artifact"]
    retained_names = {Path(artifact.path).name for artifact in artifacts}
    assert any(name.endswith("-construction-record.json") for name in retained_names)
    assert any(name.endswith("-construction-witness.json") for name in retained_names)
    assert any(name.endswith("-part-ir.json") for name in retained_names)

    validations = [
        entity for entity in entities if isinstance(entity, ValidationResult)
    ]
    generated = [
        result
        for result in validations
        if result.measured.get("method_class") == "generated_cad_authoring"
    ]
    assert generated
    assert any(
        "certified_by_replay_and_incidence"
        in result.measured.get("verification_method_classes", [])
        for result in generated
    )
    assert all(
        {ref.artifact_kind for ref in validation.evidence if isinstance(ref, ArtifactEvidenceRef)}
        >= {"facts", "step", "stl"}
        for validation in generated
    )
    evidence_artifact = next(
        artifact
        for artifact in artifacts
        if Path(artifact.path).name.endswith("-generation-evidence.json")
    )
    portable = json.loads((result.run_dir / evidence_artifact.path).read_text())
    portable_retained = portable["generated_cad"]["retained_artifacts"]
    assert {"construction_record", "construction_witness"} <= set(portable_retained)
    assert all("path" not in binding for binding in portable_retained.values())
    retained_source = portable["retained_source"]
    assert retained_source["text"].startswith("import cadquery as cq")
    assert retained_source["sha256"] == hashlib.sha256(
        retained_source["text"].encode()
    ).hexdigest()
    referenced = {
        ref.artifact
        for validation in generated
        for ref in validation.evidence
        if isinstance(ref, ArtifactEvidenceRef)
    }
    record_and_witness_ids = {
        artifact.id
        for artifact in artifacts
        if artifact.kind == "other"
        and Path(artifact.path).name.endswith(
            ("-construction-record.json", "-construction-witness.json")
        )
    }
    assert record_and_witness_ids <= referenced


def test_unexpected_authoring_exception_becomes_component_refusal(
    tmp_path: Path,
) -> None:
    def explode(_brief):
        raise RuntimeError("authoring transport exploded")

    result = AssemblyComposer(
        recipe_selector=lambda _brief: None,
        part_generator=explode,
        interference_runner=_interference,
    ).compose(
        _plan(),
        run_id="generated-fallback-failure",
        out_dir=tmp_path / "run",
        tier="mockup",
    )

    assert result.partial and not result.passed
    assert result.refusal is not None
    assert all(part.status == "failed" for part in result.parts)
    assert all(part.step is None and part.stl is None for part in result.parts)
    assert all(
        "failed closed" in part.failure_reasons[0] for part in result.parts
    )


def test_generated_cad_missing_record_fails_closed(tmp_path: Path) -> None:
    brief = _plan().executable_part_briefs(
        output_root=tmp_path,
        recipe_db_path=tmp_path / "recipes.db",
    )[0]

    def missing_record_factory(brief, root):
        store = ContentAddressedArtifactStore(root / "missing-record-published")

        class MissingRecordExecutor(_FakeGeneratedCadExecutor):
            def execute(self, *args, **kwargs):
                result = super().execute(*args, **kwargs)
                result["artifacts"] = [
                    item
                    for item in result["artifacts"]
                    if item["kind"] != "construction_record"
                ]
                return result

        return MissingRecordExecutor(brief, store), store

    result = adapt_generated_cad(
        brief,
        executor_factory=missing_record_factory,
        max_attempts=1,
    )

    assert result.verdict.value == "FAIL"
    assert result.step_path is None and result.stl_path is None
    assert "construction_record" in result.failure_reasons[0]


def test_generated_cad_initialization_failure_is_closed_not_placeholder(
    tmp_path: Path,
) -> None:
    brief = _plan().executable_part_briefs(
        output_root=tmp_path,
        recipe_db_path=tmp_path / "recipes.db",
    )[0]

    def unavailable(_brief, _root):
        raise RuntimeError("authoring unavailable")

    result = adapt_generated_cad(
        brief,
        executor_factory=unavailable,
        max_attempts=1,
    )

    assert result.verdict.value == "FAIL"
    assert result.step_path is None and result.stl_path is None
    assert "authoring unavailable" in result.failure_reasons[0]
