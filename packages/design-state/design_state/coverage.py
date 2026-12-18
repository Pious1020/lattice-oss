"""Requirement coverage analysis for Lattice design state."""

from typing import Any, Iterable


def requirement_coverage(entities: Iterable[Any]) -> dict[str, Any]:
    """Calculate the coverage of requirements by validation checks.

    Returns:
        A dict with keys:
            "covered": dict mapping requirement ID to list of check names that verified it.
            "uncovered": list of active requirement IDs that have no verifying checks.
            "unverifiable": list of active requirement IDs marked as unverifiable.
    """
    requirements = []
    validation_results = []

    for e in entities:
        # Detect requirement or validation result, supporting both Pydantic models and dicts
        if isinstance(e, dict):
            etype = e.get("type")
            if etype == "requirement":
                requirements.append(e)
            elif etype == "validation_result":
                validation_results.append(e)
        else:
            etype = getattr(e, "type", None)
            if etype == "requirement":
                requirements.append(e)
            elif etype == "validation_result":
                validation_results.append(e)

    covered = {}
    uncovered = []
    unverifiable = []

    for req in requirements:
        if isinstance(req, dict):
            req_id = req.get("id")
            is_unverifiable = req.get("unverifiable", False)
            verified_by = req.get("verified_by", [])
        else:
            req_id = getattr(req, "id", None)
            is_unverifiable = getattr(req, "unverifiable", False)
            verified_by = getattr(req, "verified_by", [])

        if verified_by is None:
            verified_by = []

        if is_unverifiable:
            unverifiable.append(req_id)
        else:
            matched_checks = []
            for vr in validation_results:
                if isinstance(vr, dict):
                    vr_check = vr.get("check")
                    vr_target = vr.get("target", {})
                else:
                    vr_check = getattr(vr, "check", None)
                    vr_target = getattr(vr, "target", {})

                if vr_target is None:
                    vr_target = {}

                # Check match conditions:
                # 1. vr_check is in verified_by list of the requirement
                # 2. vr_target points to this requirement ID
                is_match = False
                if vr_check and vr_check in verified_by:
                    is_match = True
                elif vr_target.get("requirement") == req_id or vr_target.get("req") == req_id:
                    is_match = True

                if is_match and vr_check:
                    if vr_check not in matched_checks:
                        matched_checks.append(vr_check)

            if matched_checks:
                covered[req_id] = matched_checks
            else:
                uncovered.append(req_id)

    return {
        "covered": covered,
        "uncovered": uncovered,
        "unverifiable": unverifiable,
    }
