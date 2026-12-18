def evaluate_tradeoffs(candidates: list[dict], weights: dict) -> dict:
    """
    Evaluates candidates based on weighted criteria.
    
    Args:
        candidates: A list of dicts, where each dict represents a candidate.
                    Candidates should have numeric values for the keys in weights.
        weights: A dict mapping criteria keys to their numeric weights.
        
    Returns:
        A dict containing:
            - 'ranked_candidates': list of candidates sorted by score descending.
            - 'scores': dict mapping candidate ID (or index if no ID/name) to its calculated score.
    """
    scored_candidates = []
    scores = {}
    
    for idx, candidate in enumerate(candidates):
        score = 0.0
        for criterion, weight in weights.items():
            val = candidate.get(criterion, 0.0)
            try:
                score += float(val) * float(weight)
            except (ValueError, TypeError):
                pass
        
        candidate_key = candidate.get("id") or candidate.get("name") or f"candidate_{idx}"
        scores[candidate_key] = score
        
        candidate_copy = candidate.copy()
        candidate_copy["score"] = score
        scored_candidates.append(candidate_copy)
        
    ranked_candidates = sorted(scored_candidates, key=lambda x: x["score"], reverse=True)
    
    return {
        "ranked_candidates": ranked_candidates,
        "scores": scores
    }
