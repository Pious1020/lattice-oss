from __future__ import annotations

import json
from pathlib import Path

from api.assistant import ASSISTANT_PROTOCOL_VERSION, AssistantEventType


ROOT = Path(__file__).resolve().parents[2]
VOCABULARY = ROOT / "tests" / "fixtures" / "assistant_event_vocabulary.json"


def test_server_event_vocabulary_is_classified_for_the_native_transport() -> None:
    fixture = json.loads(VOCABULARY.read_text(encoding="utf-8"))

    assert set(fixture) == {"protocol_version", "native_allowlist", "server_only"}
    assert fixture["protocol_version"] == ASSISTANT_PROTOCOL_VERSION

    native = fixture["native_allowlist"]
    server_only = fixture["server_only"]
    assert isinstance(native, list)
    assert all(isinstance(item, str) and item for item in native)
    assert len(native) == len(set(native))
    assert isinstance(server_only, dict)
    assert all(
        isinstance(event_type, str)
        and event_type
        and isinstance(reason, str)
        and reason.strip()
        for event_type, reason in server_only.items()
    )

    native_types = set(native)
    server_only_types = set(server_only)
    assert native_types.isdisjoint(server_only_types)
    assert native_types | server_only_types == {
        event_type.value for event_type in AssistantEventType
    }
