import json
from pathlib import Path
from typing import Any

from model_router.router import BudgetExceeded


def load_registry() -> list[dict[str, Any]]:
    registry_path = Path(__file__).parent / "registry.json"
    with registry_path.open() as f:
        return json.load(f)


def max_tokens_for(task: str) -> int:
    mapping = {
        "requirements": 2048,
        "cad_generation": 4096,
        "cad_repair": 4096,
        "bom_cleanup": 1024,
        "design_review": 8192,
    }
    return mapping.get(task, 1024)


def stage_budget_usd(task: str) -> float:
    mapping = {
        "generation": 0.50,
        "repair": 0.75,
        "review": 2.00,
        "extraction": 0.05,
    }
    return mapping.get(task, 0.25)


def check_stage_budget(task: str, est_usd: float) -> None:
    ceiling = stage_budget_usd(task)
    if est_usd > ceiling:
        raise BudgetExceeded(
            f"Estimated cost ${est_usd:.2f} exceeds stage ceiling ${ceiling:.2f} for task {task}"
        )
