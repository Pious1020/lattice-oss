from __future__ import annotations

from typing import Any

from .engine import DecompositionEngine


def continue_decomposition_turn(
    coordinator: Any,
    turn_id: str,
    _settings: object | None = None,
    _cancellation: object | None = None,
    *,
    engine: DecompositionEngine | None = None,
) -> Any:
    """Run and persist decomposition at AssistantCoordinator's full-plan seam."""

    turn = coordinator._user_turn(turn_id)
    result = (engine or DecompositionEngine()).decompose(
        turn.content,
        facts=turn.orchestration.get("facts", {}),
    )
    with coordinator._state_lock:
        current = coordinator._user_turn(turn_id)
        context = dict(current.orchestration)
        context["decomposition_result"] = result.to_dict()
        updated = current.model_copy(update={"orchestration": context})
        coordinator._commit([updated], f"Record decomposition result {turn_id}")
    return coordinator._finalize(
        turn_id,
        "completed" if result.summary.complete else "unsupported",
        result.render(),
    )
