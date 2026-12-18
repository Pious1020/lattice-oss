def prioritize_requirements(requirements: list[dict]) -> list[dict]:
    """Sort requirements by priority rating ('P0' -> 3, 'P1' -> 2, 'P2' -> 1) in descending order."""
    priority_map = {'P0': 3, 'P1': 2, 'P2': 1}
    return sorted(
        requirements,
        key=lambda r: priority_map.get(r.get('priority'), 0),
        reverse=True
    )
