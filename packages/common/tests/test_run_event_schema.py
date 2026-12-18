import json

from common.runlogging import get_run_logger


def test_run_event_schema_v1_roundtrip(tmp_path):
    logger = get_run_logger(tmp_path, name="run-event-schema-v1")

    event = {
        "schema_version": 1,
        "event": "run.started",
        "run_id": "run-001",
        "attempt": 1,
    }

    logger.info(json.dumps(event, sort_keys=True, separators=(",", ":")))
    for handler in logger.handlers:
        handler.flush()

    line = (tmp_path / "run.log").read_text(encoding="utf-8").strip()
    assert json.loads(line) == event
