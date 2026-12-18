import json
import pytest
from design_state.models import Transform
from design_state.migrate import (
    CURRENT_SCHEMA_VERSION,
    load_with_migration,
    migrate_entity,
)


def test_migrate_entity_v0_to_current():
    # v0 json (no field) loads and gains the stamp
    data = {
        "id": "xf-place-a",
        "type": "transform",
        "translation_mm": [1.0, 2.0, 3.0],
        "rotation_quat": [1.0, 0.0, 0.0, 0.0],
    }
    assert "schema_version" not in data

    migrated = migrate_entity(data)
    assert migrated["schema_version"] == CURRENT_SCHEMA_VERSION
    assert migrated["id"] == "xf-place-a"
    assert migrated["type"] == "transform"

    # Ensure it parses to an Entity
    entity = Transform.model_validate(migrated)
    assert entity.id == "xf-place-a"
    assert entity.schema_version == CURRENT_SCHEMA_VERSION


def test_migrate_v1_entity_to_current_without_mutating_input():
    data = {
        "id": "xf-place-a",
        "type": "transform",
        "translation_mm": [1.0, 2.0, 3.0],
        "rotation_quat": [1.0, 0.0, 0.0, 0.0],
        "schema_version": 1,
    }
    migrated = migrate_entity(data)
    assert data["schema_version"] == 1
    assert migrated["schema_version"] == CURRENT_SCHEMA_VERSION


@pytest.mark.parametrize("invalid", [True, 1.0, "1"])
def test_migrate_rejects_non_integer_schema_versions(invalid):
    with pytest.raises(ValueError, match="Invalid schema_version type"):
        migrate_entity({"id": "xf-a", "type": "transform", "schema_version": invalid})


def test_migrate_entity_already_current_passes_through():
    # already-current passes through
    data = {
        "id": "xf-place-a",
        "type": "transform",
        "translation_mm": [1.0, 2.0, 3.0],
        "rotation_quat": [1.0, 0.0, 0.0, 0.0],
        "schema_version": CURRENT_SCHEMA_VERSION,
    }
    migrated = migrate_entity(data)
    assert migrated["schema_version"] == CURRENT_SCHEMA_VERSION
    assert migrated["id"] == "xf-place-a"


def test_migrate_entity_unknown_future_version_raises():
    # unknown future version raises
    data = {
        "id": "xf-place-a",
        "type": "transform",
        "translation_mm": [1.0, 2.0, 3.0],
        "rotation_quat": [1.0, 0.0, 0.0, 0.0],
        "schema_version": CURRENT_SCHEMA_VERSION + 1,
    }
    with pytest.raises(ValueError, match="Unknown future schema version"):
        migrate_entity(data)


def test_load_with_migration_v0_file(tmp_path):
    # Tests loading a v0 JSON file (no schema_version) via load_with_migration
    file_path = tmp_path / "entity_v0.json"
    data = {
        "id": "xf-place-a",
        "type": "transform",
        "translation_mm": [1.0, 2.0, 3.0],
        "rotation_quat": [1.0, 0.0, 0.0, 0.0],
    }
    file_path.write_text(json.dumps(data))

    entity = load_with_migration(file_path)
    assert isinstance(entity, Transform)
    assert entity.id == "xf-place-a"
    assert entity.translation_mm == (1.0, 2.0, 3.0)


def test_load_with_migration_current_file(tmp_path):
    file_path = tmp_path / "entity_v1.json"
    data = {
        "id": "xf-place-a",
        "type": "transform",
        "translation_mm": [1.0, 2.0, 3.0],
        "rotation_quat": [1.0, 0.0, 0.0, 0.0],
        "schema_version": CURRENT_SCHEMA_VERSION,
    }
    file_path.write_text(json.dumps(data))

    entity = load_with_migration(file_path)
    assert isinstance(entity, Transform)
    assert entity.id == "xf-place-a"
