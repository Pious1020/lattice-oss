from __future__ import annotations

from types import SimpleNamespace

import assembly_composer.engine_mating as engine_mating
from assembly_graph import AssemblyPart
from assembly_graph.fits import MeasuredCylindricalFeature


def _part(component_id: str) -> AssemblyPart:
    return AssemblyPart(component_id, (component_id.encode().hex() + "0" * 64)[:64])


def _parts(*, crankcase: bool) -> dict[str, AssemblyPart]:
    component_ids = {
        engine_mating.PISTON,
        engine_mating.CONNECTING_ROD,
        engine_mating.WRIST_PIN,
        engine_mating.CRANKSHAFT_THROW,
        engine_mating.CYLINDER_LINER,
    }
    if crankcase:
        component_ids.add("crankcase")
    return {component_id: _part(component_id) for component_id in component_ids}


def _crank_main(parts: dict[str, AssemblyPart]) -> MeasuredCylindricalFeature:
    return MeasuredCylindricalFeature(
        component_id=engine_mating.CRANKSHAFT_THROW,
        feature_id="main_journal",
        role="shaft",
        diameter_mm=50.0,
        artifact_sha256=parts[engine_mating.CRANKSHAFT_THROW].artifact_sha256,
        axis=(1.0, 0.0, 0.0),
        axis_offset_mm=(0.0, 0.0, 80.0),
        axial_intervals_mm=((-10.0, 10.0),),
    )


def _capture_builder(monkeypatch):
    captured = {}

    def build_verified_mating_set(**kwargs):
        captured.update(kwargs)
        return captured

    monkeypatch.setattr(engine_mating, "build_verified_mating_set", build_verified_mating_set)
    return captured


def test_default_path_uses_measured_crankcase_relations(monkeypatch) -> None:
    parts = _parts(crankcase=True)
    crank_main = _crank_main(parts)
    measured_ground = object()
    measured_deck = object()
    calls = []

    def measure(crankcase, measured_feature):
        calls.append((crankcase, measured_feature))
        return SimpleNamespace(
            ground_relation=measured_ground,
            deck_relation=measured_deck,
        )

    monkeypatch.setattr(engine_mating, "measure_crankcase_placement", measure)
    captured = _capture_builder(monkeypatch)

    engine_mating.compose_verified_mating_set(
        engine_mating.default_reciprocating_engine_mating_plan(),
        parts,
        (crank_main,),
    )

    assert calls == [(parts["crankcase"], crank_main)]
    assert captured["ground_relation"] is measured_ground
    assert captured["deck_relation"] is measured_deck


def test_verified_wrong_measured_relations_are_not_replaced_by_declarations(monkeypatch) -> None:
    parts = _parts(crankcase=True)
    crank_main = _crank_main(parts)
    measured_wrong_ground = SimpleNamespace(status="verified_wrong")
    measured_wrong_deck = SimpleNamespace(status="verified_wrong")
    declaration_calls = []

    monkeypatch.setattr(
        engine_mating,
        "measure_crankcase_placement",
        lambda *_args: SimpleNamespace(
            ground_relation=measured_wrong_ground,
            deck_relation=measured_wrong_deck,
        ),
    )
    monkeypatch.setattr(
        engine_mating,
        "declared_crank_ground_relation",
        lambda *_args: declaration_calls.append("ground"),
    )
    monkeypatch.setattr(
        engine_mating,
        "declared_cylinder_deck_relation",
        lambda *_args: declaration_calls.append("deck"),
    )
    captured = _capture_builder(monkeypatch)

    engine_mating.compose_verified_mating_set(
        engine_mating.default_reciprocating_engine_mating_plan(),
        parts,
        (crank_main,),
    )

    assert declaration_calls == []
    assert captured["ground_relation"] is measured_wrong_ground
    assert captured["deck_relation"] is measured_wrong_deck


def test_missing_crankcase_or_main_feature_keeps_declared_relations(monkeypatch) -> None:
    declared_ground = object()
    declared_deck = object()
    monkeypatch.setattr(
        engine_mating,
        "measure_crankcase_placement",
        lambda *_args: (_ for _ in ()).throw(AssertionError("measurement must not run")),
    )
    monkeypatch.setattr(
        engine_mating,
        "declared_crank_ground_relation",
        lambda *_args: declared_ground,
    )
    monkeypatch.setattr(
        engine_mating,
        "declared_cylinder_deck_relation",
        lambda *_args: declared_deck,
    )
    captured = _capture_builder(monkeypatch)

    engine_mating.compose_verified_mating_set(
        engine_mating.default_reciprocating_engine_mating_plan(),
        _parts(crankcase=False),
        (),
    )
    assert captured["ground_relation"] is declared_ground
    assert captured["deck_relation"] is declared_deck

    captured.clear()
    engine_mating.compose_verified_mating_set(
        engine_mating.default_reciprocating_engine_mating_plan(),
        _parts(crankcase=True),
        (),
    )
    assert captured["ground_relation"] is declared_ground
    assert captured["deck_relation"] is declared_deck


def test_explicit_relations_bypass_default_measurement(monkeypatch) -> None:
    parts = _parts(crankcase=True)
    crank_main = _crank_main(parts)
    explicit_ground = object()
    explicit_deck = object()
    monkeypatch.setattr(
        engine_mating,
        "measure_crankcase_placement",
        lambda *_args: (_ for _ in ()).throw(AssertionError("explicit path must win")),
    )
    captured = _capture_builder(monkeypatch)

    engine_mating.compose_verified_mating_set(
        engine_mating.default_reciprocating_engine_mating_plan(),
        parts,
        (crank_main,),
        ground_relation=explicit_ground,
        deck_relation=explicit_deck,
    )

    assert captured["ground_relation"] is explicit_ground
    assert captured["deck_relation"] is explicit_deck
