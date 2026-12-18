import sys

import pytest
from bom import HEAT_SET_INSERTS
from cad_ir import Boss, build_part_ir
from design_state import (
    Component,
    DesignBrief,
    InputArtifact,
    Interface,
    PartSpec,
    Project,
    Requirement,
)

from agent_orchestrator.controller import (
    DesignRunController,
    RunState,
    _validated_catalog_reference_binding,
)
from agent_orchestrator.enclosure_intake import (
    materialize_catalog_pcb_reference,
    plan_enclosure_state,
)


def _brief(params, *, suffix="vertical"):
    return DesignBrief(
        id=f"brf-enclosure-{suffix}",
        project=f"prj-enclosure-{suffix}",
        text="Canonical enclosure vertical test",
        params=params,
    )


def _vent_params():
    return {
        "vent_wall": "+x",
        "vent_count": 3,
        "vent_slot_width_mm": 4.0,
        "vent_slot_height_mm": 4.0,
        "vent_spacing_mm": 2.0,
        "vent_center_u_mm": 0.0,
        "vent_center_z_mm": 10.0,
        "vent_min_ligament_mm": 2.0,
    }


def test_catalog_pcb_rejects_noncanonical_id_before_filesystem_write(tmp_path):
    entities, _stacks = plan_enclosure_state(
        _brief({}, suffix="catalog-id"),
        reference_components={"cmp-pcb"},
    )

    with pytest.raises(ValueError, match="canonical inp- id"):
        materialize_catalog_pcb_reference(
            entities,
            tmp_path,
            artifact_id="inp-../../escape",
        )

    assert not (tmp_path / "inputs").exists()


@pytest.mark.parametrize(
    "provenance_update",
    [
        {"source": "customer-asserted-catalog"},
        {"dimensions_mm": [61.0, 40.0, 1.6]},
        {"mount_points_mm": [[0.0, 0.0]]},
    ],
)
def test_catalog_approval_requires_authenticated_fixture_provenance(
    tmp_path,
    provenance_update,
):
    entities, _stacks = plan_enclosure_state(
        _brief({}, suffix="catalog-auth"),
        reference_components={"cmp-pcb"},
    )
    catalog_pcb = materialize_catalog_pcb_reference(
        entities,
        tmp_path,
        artifact_id="inp-enclosure-test-catalog-auth",
    )
    component = next(
        entity
        for entity in entities
        if isinstance(entity, Component) and entity.id == "cmp-pcb"
    )
    interface = next(
        entity
        for entity in entities
        if isinstance(entity, Interface) and entity.id == "ifc-pcb-holes"
    )
    forged = catalog_pcb.model_copy(
        update={
            "provenance": {
                **catalog_pcb.provenance,
                **provenance_update,
            }
        }
    )

    with pytest.raises(RuntimeError, match="catalog-approved reference"):
        _validated_catalog_reference_binding(component, interface, forged)


def test_enclosure_runs_from_canonical_brief_to_packaged(tmp_path, monkeypatch):
    import re
    from datetime import datetime, timezone

    from agent_orchestrator import controller as controller_module
    from cad_runner import runner as runner_module

    monkeypatch.delitem(sys.modules, "state_builder", raising=False)
    observed_timeouts: list[tuple[str, int | None]] = []
    real_part_runner = controller_module.run_part_script
    real_interference_runner = controller_module.run_interference
    real_reference_runner = runner_module.run_reference_step_facts

    def recording_part_runner(*args, **kwargs):
        observed_timeouts.append(("part", kwargs.get("timeout_s")))
        return real_part_runner(*args, **kwargs)

    def recording_reference_runner(*args, **kwargs):
        observed_timeouts.append(("reference", kwargs.get("timeout_s")))
        return real_reference_runner(*args, **kwargs)

    def recording_interference_runner(*args, **kwargs):
        observed_timeouts.append(("interference", kwargs.get("timeout_s")))
        return real_interference_runner(*args, **kwargs)

    monkeypatch.setattr(controller_module, "run_part_script", recording_part_runner)
    monkeypatch.setattr(
        controller_module,
        "run_interference",
        recording_interference_runner,
    )
    monkeypatch.setattr(
        runner_module,
        "run_reference_step_facts",
        recording_reference_runner,
    )
    brief = DesignBrief(
        id="brf-enclosure-01",
        project="prj-enclosure-01",
        text="Electronics enclosure for generic 60x40mm PCB",
        params={
            "pcb_x_mm": 60.0,
            "pcb_y_mm": 40.0,
            "pcb_thickness_mm": 1.6,
            "pcb_hole_pitch_x_mm": 50.0,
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
        },
    )

    entities, stacks = plan_enclosure_state(
        brief,
        reference_components={"cmp-pcb"},
    )
    catalog_pcb = materialize_catalog_pcb_reference(
        entities,
        tmp_path,
        artifact_id="inp-enclosure-test-catalog-pcb",
    )
    entities.append(catalog_pcb)
    # Captured before the run so the created_at freshness assertion below stays
    # a staleness check rather than an implicit ceiling on run duration.
    run_started_at = datetime.now(timezone.utc)
    result = DesignRunController(
        run_id="run-enclosure-brief-01",
        project_id=brief.project,
        entities=entities,
        out_dir=tmp_path.resolve(),
        joint_stacks=stacks,
        cad_timeout_s=180,
    ).execute()

    assert result.passed is True
    assert result.state == RunState.PACKAGED
    assert observed_timeouts.count(("part", 180)) == 2
    assert observed_timeouts.count(("reference", 180)) == 1
    assert observed_timeouts.count(("interference", 180)) == 1
    assert "state_builder" not in sys.modules

    # Assert Project id and created_at
    project = next(entity for entity in entities if isinstance(entity, Project))
    assert project.id == brief.project
    assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", project.created_at)
    dt = datetime.strptime(project.created_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert abs((run_started_at - dt).total_seconds()) < 60

    assert (
        next(
            entity
            for entity in entities
            if isinstance(entity, PartSpec) and entity.id == "spec-enc-base"
        ).parameters["size_x_mm"]
        == 92.0
    )
    assert (
        next(
            entity
            for entity in entities
            if isinstance(entity, Interface) and entity.id == "ifc-pcb-holes"
        ).spec["dx_mm"]
        == 50.0
    )

    # Assert PCB keys
    pcb_comp = next(
        entity for entity in entities if isinstance(entity, Component) and entity.id == "cmp-pcb"
    )
    assert pcb_comp.source.get("key") == "generic-pcb-60x40-v1"
    assert pcb_comp.geometry.kind == "step_ref"
    assert pcb_comp.geometry.sha256 == catalog_pcb.sha256
    assert pcb_comp.geometry.approval == "catalog_approved"
    assert isinstance(catalog_pcb, InputArtifact)
    assert (tmp_path / catalog_pcb.path).is_file()
    pcb_ifc = next(
        entity
        for entity in entities
        if isinstance(entity, Interface) and entity.id == "ifc-pcb-holes"
    )
    assert pcb_ifc.stable_key == "generic-pcb-60x40-v1/mount-holes"
    assert pcb_ifc.spec["installation_sequence"] == "preinstall_before_mating"
    assert pcb_ifc.spec["body_thickness_mm"] == 1.6

    # Assert M3 McMaster/head metadata
    pcb_screw = next(
        entity
        for entity in entities
        if isinstance(entity, Component) and entity.id == "cmp-screws-pcb"
    )
    assert pcb_screw.source.get("vendor") == "McMaster-Carr"
    assert pcb_screw.source.get("mpn") == "92095A182"
    assert pcb_screw.fastener.standard == "ISO 7380-1"
    assert pcb_screw.fastener.head == "button"
    assert pcb_screw.fastener.head_dia_mm == 5.7
    assert pcb_screw.fastener.head_h_mm == 1.65
    lid_screw = next(
        entity
        for entity in entities
        if isinstance(entity, Component) and entity.id == "cmp-screws-lid"
    )
    assert lid_screw.fastener.standard == "ISO 7380-1"


def test_enclosure_pcb_encoding():
    brief = DesignBrief(
        id="brf-enclosure-02",
        project="prj-enclosure-02",
        text="Electronics enclosure for generic 75.5x50mm PCB",
        params={
            "pcb_x_mm": 75.5,
            "pcb_y_mm": 50.0,
        },
    )
    entities, _ = plan_enclosure_state(brief)
    pcb_comp = next(
        entity for entity in entities if isinstance(entity, Component) and entity.id == "cmp-pcb"
    )
    assert pcb_comp.source.get("key") == "generic-pcb-75.5x50-v1"
    assert pcb_comp.source.get("provenance") == "brief_params"
    assert "library" not in pcb_comp.source
    pcb_ifc = next(
        entity
        for entity in entities
        if isinstance(entity, Interface) and entity.id == "ifc-pcb-holes"
    )
    assert pcb_ifc.stable_key == "generic-pcb-75.5x50-v1/mount-holes"


def test_missing_mount_pitch_preserves_the_default_edge_inset_on_smaller_pcbs():
    brief = _brief(
        {
            "pcb_x_mm": 50.0,
            "pcb_y_mm": 40.0,
            "wall_thickness_mm": 2.5,
        },
        suffix="resolved-mount-pitch",
    )

    entities, _ = plan_enclosure_state(
        brief,
        reference_components={"cmp-pcb"},
    )
    pcb_ifc = next(
        entity
        for entity in entities
        if isinstance(entity, Interface) and entity.id == "ifc-pcb-holes"
    )

    assert brief.params["pcb_hole_pitch_x_mm"] == 42.0
    assert brief.params["pcb_hole_pitch_y_mm"] == 32.0
    assert pcb_ifc.spec["dx_mm"] == 42.0
    assert pcb_ifc.spec["dy_mm"] == 32.0


def test_enclosure_upgrades_narrow_requested_bosses_to_insert_minimum_od():
    brief = _brief({"standoff_od_mm": 4.5}, suffix="boss-od-upgrade")
    entities, _ = plan_enclosure_state(brief)
    by_id = {entity.id: entity for entity in entities}
    minimum_boss_od = HEAT_SET_INSERTS["M3"][2]

    assert brief.params["standoff_od_mm"] == minimum_boss_od
    base_spec = by_id["spec-enc-base"]
    assert isinstance(base_spec, PartSpec)
    assert base_spec.parameters["boss_od_mm"] == minimum_boss_od

    interfaces = {
        entity.id: entity for entity in entities if isinstance(entity, Interface)
    }
    base_ir = build_part_ir(base_spec, interfaces)
    bosses = [feature for feature in base_ir.features if isinstance(feature, Boss)]
    assert len(bosses) == 8
    assert {boss.od_mm for boss in bosses} == {minimum_boss_od}


def test_non_m3_fails_clearly():
    import pytest

    brief = DesignBrief(
        id="brf-enclosure-03",
        project="prj-enclosure-03",
        text="Electronics enclosure for generic 60x40mm PCB with M4 thread",
        params={
            "fastener_thread": "M4",
        },
    )
    with pytest.raises(ValueError, match="M3"):
        plan_enclosure_state(brief)


def test_usb_c_requires_explicit_positive_clearance():
    connector_params = {
        "connector_type": "usb_c",
        "connector_wall": "+x",
        "connector_center_u_mm": 0.0,
        "connector_center_z_mm": 8.0,
    }
    for clearance in (None, 0.0, -0.1, float("nan")):
        params = dict(connector_params)
        if clearance is not None:
            params["connector_clearance_mm"] = clearance
        brief = DesignBrief(
            id="brf-enclosure-usb-c-invalid",
            project="prj-enclosure-usb-c-invalid",
            text="USB-C enclosure with incomplete clearance evidence",
            params=params,
        )

        with pytest.raises(ValueError, match="connector_clearance_mm"):
            plan_enclosure_state(brief)


def test_ventilation_intake_is_deterministic_structured_and_connected():
    first, _ = plan_enclosure_state(_brief(_vent_params(), suffix="vent-a"))
    second, _ = plan_enclosure_state(_brief(_vent_params(), suffix="vent-b"))

    first_interface = next(
        entity
        for entity in first
        if isinstance(entity, Interface) and entity.id == "ifc-base-ventilation"
    )
    second_interface = next(
        entity
        for entity in second
        if isinstance(entity, Interface) and entity.id == "ifc-base-ventilation"
    )
    spec = first_interface.spec
    assert first_interface.kind == "slot"
    assert first_interface.stable_key == "spec-enc-base/ventilation"
    assert spec["pattern_kind"] == "vent_slots"
    assert spec["wall"] == "+x"
    assert spec["count"] == 3
    assert spec["spacing_mm"] == 2.0
    assert spec["min_ligament_mm"] == 2.0
    assert spec["target_open_area_mm2"] == 48.0
    assert [slot["id"] for slot in spec["slots"]] == [
        "vent-slot-ifc-base-ventilation-0",
        "vent-slot-ifc-base-ventilation-1",
        "vent-slot-ifc-base-ventilation-2",
    ]
    assert [slot["center_u_mm"] for slot in spec["slots"]] == [-6.0, 0.0, 6.0]
    assert spec["slots"] == second_interface.spec["slots"]
    assert spec["wall_ref"] == {
        "component": "cmp-enc-base",
        "frame": "frm-base",
        "wall": "+x",
        "size_x_mm": 88.0,
        "size_y_mm": 68.0,
        "height_mm": 20.0,
        "wall_thickness_mm": 2.0,
        "floor_thickness_mm": 2.0,
        "lateral_span_mm": 68.0,
        "lateral_min_mm": -34.0,
        "lateral_max_mm": 34.0,
        "floor_top_z_mm": 2.0,
        "rim_bottom_z_mm": 18.0,
        "rim_top_z_mm": 20.0,
        "wall_inner_plane_mm": 42.0,
    }
    assert spec["keepout_evidence"]["status"] == "pass"
    assert spec["keepout_evidence"]["collisions"] == []
    assert {zone["kind"] for zone in spec["keepout_evidence"]["zone_evidence"]} >= {
        "component_keepout",
        "boss_keepout",
        "fastener_keepout",
    }

    requirement = next(
        entity
        for entity in first
        if isinstance(entity, Requirement) and entity.id == "req-ventilation"
    )
    project = next(entity for entity in first if isinstance(entity, Project))
    base = next(
        entity
        for entity in first
        if isinstance(entity, Component) and entity.id == "cmp-enc-base"
    )
    base_spec = next(
        entity
        for entity in first
        if isinstance(entity, PartSpec) and entity.id == "spec-enc-base"
    )
    assert requirement.source == "user"
    assert requirement.verified_by == ["chk-postconditions"]
    assert requirement.applies_to == ["ifc-base-ventilation"]
    assert requirement.params["provenance"]["brief"] == "brf-enclosure-vent-a"
    assert "req-ventilation" in project.requirements
    assert "ifc-base-ventilation" in base.interfaces
    assert "ifc-base-ventilation" in base_spec.must_satisfy_interfaces
    assert "chk-postconditions" in base_spec.postconditions


@pytest.mark.parametrize(
    "missing_key",
    [
        "vent_wall",
        "vent_count",
        "vent_slot_width_mm",
        "vent_slot_height_mm",
        "vent_spacing_mm",
        "vent_center_u_mm",
        "vent_center_z_mm",
        "vent_min_ligament_mm",
    ],
)
def test_ventilation_requires_every_structured_fact(missing_key):
    params = _vent_params()
    params.pop(missing_key)
    with pytest.raises(ValueError, match=missing_key):
        plan_enclosure_state(_brief(params, suffix=f"vent-missing-{missing_key}"))


@pytest.mark.parametrize("count", [True, 1, 2.5])
def test_ventilation_requires_integer_count_of_at_least_two(count):
    params = _vent_params()
    params["vent_count"] = count
    with pytest.raises(ValueError, match="vent_count"):
        plan_enclosure_state(_brief(params, suffix="vent-count"))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("vent_slot_width_mm", 0.0),
        ("vent_slot_height_mm", -1.0),
        ("vent_spacing_mm", float("nan")),
        ("vent_min_ligament_mm", False),
    ],
)
def test_ventilation_requires_positive_finite_dimensions(key, value):
    params = _vent_params()
    params[key] = value
    with pytest.raises(ValueError, match=key):
        plan_enclosure_state(_brief(params, suffix=f"vent-invalid-{key}"))


def test_ventilation_spacing_must_preserve_minimum_ligament():
    params = _vent_params()
    params["vent_spacing_mm"] = 1.9
    with pytest.raises(ValueError, match="vent_spacing_mm"):
        plan_enclosure_state(_brief(params, suffix="vent-spacing"))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"vent_center_u_mm": 33.0}, "out of bounds"),
        ({"vent_center_z_mm": 4.0}, "too low"),
        ({"vent_center_z_mm": 16.0}, "too high"),
    ],
)
def test_ventilation_slot_and_ligament_must_remain_inside_wall(changes, message):
    params = _vent_params()
    params.update(changes)
    with pytest.raises(ValueError, match=message):
        plan_enclosure_state(_brief(params, suffix="vent-wall-bounds"))


def test_ventilation_rejects_same_wall_usb_c_collision():
    params = _vent_params()
    params.update(
        {
            "vent_count": 2,
            "vent_slot_width_mm": 3.0,
            "vent_slot_height_mm": 3.0,
            "vent_center_z_mm": 8.0,
            "connector_type": "usb_c",
            "connector_wall": "+x",
            "connector_center_u_mm": 0.0,
            "connector_center_z_mm": 8.0,
            "connector_clearance_mm": 0.3,
        }
    )
    with pytest.raises(ValueError, match="USB-C"):
        plan_enclosure_state(_brief(params, suffix="vent-usb-collision"))


def test_ventilation_records_same_wall_usb_c_as_expanded_protected_zone():
    params = _vent_params()
    params.update(
        {
            "vent_center_u_mm": 18.0,
            "connector_type": "usb_c",
            "connector_wall": "+x",
            "connector_center_u_mm": -15.0,
            "connector_center_z_mm": 8.0,
            "connector_clearance_mm": 0.3,
        }
    )
    entities, _ = plan_enclosure_state(_brief(params, suffix="vent-usb-clear"))
    interface = next(
        entity
        for entity in entities
        if isinstance(entity, Interface) and entity.id == "ifc-base-ventilation"
    )
    usb_zone = next(
        zone
        for zone in interface.spec["protected_zones"]
        if zone["id"] == "zone-usb-c-interface"
    )
    assert usb_zone["kind"] == "interface_keepout"
    assert usb_zone["interface"] == "ifc-base-usb-c-port"
    assert usb_zone["reaches_selected_wall"] is True
    assert usb_zone["expanded_by_minimum_ligament_mm"] == 2.0
    assert interface.spec["keepout_evidence"]["usb_c_same_wall_checked"] is True


def test_ventilation_rejects_projected_boss_collision():
    params = _vent_params()
    params.update(
        {
            "corner_inset_mm": 2.0,
            "vent_count": 2,
            "vent_slot_width_mm": 2.0,
            "vent_slot_height_mm": 2.0,
            "vent_spacing_mm": 1.0,
            "vent_min_ligament_mm": 1.0,
            "vent_center_u_mm": 30.5,
        }
    )
    with pytest.raises(ValueError, match="protected zone zone-lid-boss"):
        plan_enclosure_state(_brief(params, suffix="vent-boss-collision"))


def test_component_height_evidence_is_explicit_and_connected():
    entities, _ = plan_enclosure_state(
        _brief(
            {
                "component_height_mm": 6.0,
                "component_height_provenance": "user",
                "component_min_clearance_mm": 1.5,
            },
            suffix="height-supplied",
        )
    )
    pcb = next(
        entity
        for entity in entities
        if isinstance(entity, Component) and entity.id == "cmp-pcb"
    )
    interface = next(
        entity
        for entity in entities
        if isinstance(entity, Interface) and entity.id == "ifc-pcb-height-envelope"
    )
    requirement = next(
        entity
        for entity in entities
        if isinstance(entity, Requirement) and entity.id == "req-component-height"
    )
    project = next(entity for entity in entities if isinstance(entity, Project))
    part_specs = [entity for entity in entities if isinstance(entity, PartSpec)]

    assert pcb.height_evidence.height_mm == 6.0
    assert pcb.height_evidence.provenance == "user"
    assert pcb.height_evidence.datum == "pcb_top"
    assert pcb.height_evidence.source == {
        "kind": "brief_parameter",
        "brief": "brf-enclosure-height-supplied",
        "parameter": "component_height_mm",
        "provenance_parameter": "component_height_provenance",
    }
    assert interface.kind == "clearance_envelope"
    assert interface.stable_key == "generic-pcb-60x40-v1/height-envelope"
    assert interface.spec["minimum_clearance_mm"] == 1.5
    assert interface.spec["mounting_datum_z_mm"] == 8.6
    assert interface.spec["evidence_component"] == "cmp-pcb"
    assert interface.spec["lid_reference"]["component"] == "cmp-enc-base"
    assert interface.spec["internal_envelope"]["lid_underside_z_mm"] == 20.0
    assert requirement.source == "user"
    assert requirement.verified_by == ["chk-component-height-envelope"]
    assert requirement.applies_to == ["ifc-pcb-height-envelope"]
    assert "req-component-height" in project.requirements
    assert "ifc-pcb-height-envelope" in pcb.interfaces
    assert all(
        "ifc-pcb-height-envelope" not in part_spec.must_satisfy_interfaces
        for part_spec in part_specs
    )


def test_missing_component_height_is_preserved_as_missing_evidence():
    entities, _ = plan_enclosure_state(
        _brief(
            {
                "component_height_mm": None,
                "component_min_clearance_mm": 1.5,
            },
            suffix="height-missing",
        )
    )
    pcb = next(
        entity
        for entity in entities
        if isinstance(entity, Component) and entity.id == "cmp-pcb"
    )
    assert pcb.height_evidence.height_mm is None
    assert pcb.height_evidence.provenance == "missing"
    assert pcb.height_evidence.source["kind"] == "missing_brief_parameter"


def test_supplied_component_height_requires_explicit_provenance():
    with pytest.raises(ValueError, match="component_height_provenance"):
        plan_enclosure_state(
            _brief(
                {
                    "component_height_mm": 6.0,
                    "component_min_clearance_mm": 1.5,
                },
                suffix="height-no-provenance",
            )
        )


@pytest.mark.parametrize(
    "params",
    [
        {"component_height_mm": 6.0, "component_height_provenance": "user"},
        {
            "component_height_mm": 6.0,
            "component_height_provenance": "user",
            "component_min_clearance_mm": 0.0,
        },
    ],
)
def test_component_height_vertical_requires_positive_minimum_clearance(params):
    with pytest.raises(ValueError, match="component_min_clearance_mm"):
        plan_enclosure_state(_brief(params, suffix="height-clearance"))


@pytest.mark.parametrize("height", [0.0, -1.0, float("nan"), True])
def test_component_height_must_be_positive_when_supplied(height):
    with pytest.raises(ValueError, match="component_height_mm"):
        plan_enclosure_state(
            _brief(
                {
                    "component_height_mm": height,
                    "component_height_provenance": "user",
                    "component_min_clearance_mm": 1.5,
                },
                suffix="height-invalid",
            )
        )
