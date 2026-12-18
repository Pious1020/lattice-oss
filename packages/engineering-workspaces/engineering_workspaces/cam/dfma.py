"""Conservative adapter from explicit CAM evidence to the shared DFM evaluator."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from .models import CamWorkspace, ManufacturingDisposition, SimulationReport, ToolpathPlan

DfmStatus = Literal[
    "pass",
    "fail",
    "warning",
    "not_applicable",
    "not_evaluated",
    "unsupported",
    "unavailable",
    "execution_error",
]


@dataclass(frozen=True, slots=True)
class CamDfmFinding:
    rule_id: str
    title: str
    status: DfmStatus
    message: str
    evidence: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "title": self.title,
            "status": self.status,
            "message": self.message,
            "evidence": self.evidence,
        }


@dataclass(frozen=True, slots=True)
class CamDfmReport:
    status: DfmStatus
    evaluator_status: DfmStatus
    evaluator_result: dict[str, Any] | None
    cam_findings: tuple[CamDfmFinding, ...]
    units: Literal["mm"] = "mm"
    disposition: ManufacturingDisposition = ManufacturingDisposition()

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "evaluator_status": self.evaluator_status,
            "evaluator_result": self.evaluator_result,
            "cam_findings": [item.to_dict() for item in self.cam_findings],
            "units": self.units,
            "disposition": self.disposition.to_dict(),
        }


def _cam_findings(
    workspace: CamWorkspace,
    plan: ToolpathPlan,
    simulation: SimulationReport | None,
) -> tuple[CamDfmFinding, ...]:
    used = {record.tool_id for record in plan.operations}
    tools = tuple(workspace.tool(identifier) for identifier in sorted(used))
    standards = [tool.standard for tool in tools]
    if not standards or any(value is None for value in standards):
        standard_status: DfmStatus = "not_evaluated"
        standard_message = "Standard/common status is missing for one or more used cutting tools."
    elif all(standards):
        standard_status = "pass"
        standard_message = "Every cutting tool represented in the plan is explicitly marked standard/common."
    else:
        standard_status = "warning"
        standard_message = "One or more represented cutting tools are explicitly non-standard."
    findings = [
        CamDfmFinding(
            "cam_standard_tools",
            "Standard/common cutting tools",
            standard_status,
            standard_message,
            {
                "tools": [
                    {"id": tool.id, "version": tool.version, "standard": tool.standard}
                    for tool in tools
                ]
            },
        ),
        CamDfmFinding(
            "cam_represented_setups",
            "Represented setups and reorientations",
            "pass" if plan.operations else "not_evaluated",
            (
                "The neutral plan references one explicit WCS and therefore represents one setup "
                "and zero reorientations; this is not a claim about unrepresented manufacturing work."
                if plan.operations
                else "No operations are present, so represented setup count was not evaluated."
            ),
            {
                "represented_setup_count": 1 if plan.operations else None,
                "represented_reorientation_count": 0 if plan.operations else None,
                "frame_id": workspace.wcs.id,
            },
        ),
    ]
    if simulation is None:
        findings.append(
            CamDfmFinding(
                "cam_nominal_tool_access",
                "Nominal tool and holder access",
                "not_evaluated",
                "No matching simulation report was supplied; access was not evaluated.",
                {},
            )
        )
    else:
        relevant = [
            issue
            for issue in simulation.issues
            if issue.code
            in {
                "cutter_fixture_collision",
                "holder_fixture_collision",
                "holder_stock_collision",
                "machine_envelope_exceeded",
            }
        ]
        if any(issue.severity == "hard" for issue in relevant):
            access_status: DfmStatus = "fail"
            access_message = "Nominal replay found a declared access collision or envelope violation."
        elif any(issue.severity == "unknown" for issue in relevant):
            access_status = "not_evaluated"
            access_message = "Nominal access evidence remains unknown."
        else:
            access_status = "pass"
            access_message = "Bounded nominal replay found no declared access collision."
        findings.append(
            CamDfmFinding(
                "cam_nominal_tool_access",
                "Nominal tool and holder access",
                access_status,
                access_message,
                {
                    "simulation_sha256": simulation.sha256,
                    "issue_codes": [issue.code for issue in relevant],
                    "resolution_mm": simulation.resolution_mm,
                },
            )
        )
    findings.append(
        CamDfmFinding(
            "cam_manufacturing_approval",
            "Human manufacturing approval",
            "not_evaluated",
            "CAM planning and replay evidence is permanently unapproved and is not machine-ready.",
            {
                "approval_state": "unapproved",
                "machine_ready": False,
                "human_manufacturing_approval_required": True,
            },
        )
    )
    return tuple(findings)


def _overall_status(evaluator: DfmStatus, findings: tuple[CamDfmFinding, ...]) -> DfmStatus:
    statuses = {evaluator, *(item.status for item in findings)}
    for status in (
        "execution_error",
        "unavailable",
        "fail",
        "unsupported",
        "warning",
        "not_evaluated",
        "pass",
        "not_applicable",
    ):
        if status in statuses:
            return status  # type: ignore[return-value]
    return "not_evaluated"


def evaluate_cam_dfm(
    workspace: CamWorkspace,
    plan: ToolpathPlan,
    simulation: SimulationReport | None = None,
) -> CamDfmReport:
    """Evaluate only declared CAM facts; unknown inputs remain not evaluated."""

    if (
        plan.workspace_id != workspace.id
        or plan.workspace_digest != workspace.digest
        or plan.generation != workspace.generation
    ):
        raise ValueError("DFM plan is stale or belongs to another workspace")
    if simulation is not None and (
        simulation.workspace_digest != workspace.digest or simulation.plan_sha256 != plan.sha256
    ):
        raise ValueError("DFM simulation evidence does not match the workspace and plan")
    findings = _cam_findings(workspace, plan, simulation)
    try:
        from dfma import evaluate_dfma
    except ImportError:
        return CamDfmReport("unavailable", "unavailable", None, findings)

    tolerance: dict[str, Any] | None = None
    plus = workspace.functional_tolerance_plus_mm
    minus = workspace.functional_tolerance_minus_mm
    if plus is not None or minus is not None or workspace.process_capability_tolerance_mm is not None:
        tolerance = {
            "feature": "workspace_functional_tolerance_mm",
            "plus": plus,
            "minus": minus,
            "capability": workspace.process_capability_tolerance_mm,
            "evidence_ref": workspace.source_geometry.id,
        }
    design = {
        "parts": [
            {
                "id": workspace.source_geometry.id,
                "name": "hash-bound CAM source geometry",
                "material": workspace.material.id,
                "material_standard": workspace.material.standard,
                "geometry": "measured_2.5d_regions",
                "process": "subtractive_machining",
                "process_capability_tolerance": workspace.process_capability_tolerance_mm,
                "tolerance": tolerance,
                "evidence_ref": workspace.source_geometry.id,
            }
        ],
        "operations": [
            {
                "name": record.kind,
                "part_id": workspace.source_geometry.id,
                "axis": workspace.wcs.id,
                "attributes": {
                    "operation_id": record.id,
                    "operation_digest": record.digest,
                    "tool_id": record.tool_id,
                },
            }
            for record in plan.operations
        ],
        "materials": [
            {
                "name": workspace.material.id,
                "standard": workspace.material.standard,
                "evidence_ref": workspace.material.provenance[0]
                if workspace.material.provenance
                else None,
            }
        ],
        "processes": [
            {
                "name": "subtractive_machining",
                "capability_tolerance": workspace.process_capability_tolerance_mm,
                "evidence_ref": workspace.machine.id,
            }
        ],
        "metadata": {
            "units": "mm",
            "cam_plan_sha256": plan.sha256,
            "simulation_sha256": None if simulation is None else simulation.sha256,
        },
    }
    try:
        result = evaluate_dfma(design)
        evaluator_result = result.to_dict()
        evaluator_status: DfmStatus = result.status.value
    except Exception:  # The adapter preserves evaluator failure without fabricating a result.
        evaluator_result = None
        evaluator_status = "execution_error"
    return CamDfmReport(
        _overall_status(evaluator_status, findings),
        evaluator_status,
        evaluator_result,
        findings,
    )
