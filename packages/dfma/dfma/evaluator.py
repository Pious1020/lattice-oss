"""Deterministic DFM/DFA evaluator with auditable findings."""
from __future__ import annotations

from typing import Any, Mapping

from engineering_math import (
    Length,
    Stress,
    ThreadGeometryUnavailableError,
    ValidationEvidence,
    analyze_thread_engagement,
)
from engineering_reference import EngineeringReferenceLookupError

from .models import (
    DesignInput,
    EvaluationResult,
    Finding,
    FindingClassification,
    PartInput,
    Status,
    coerce_design,
)


def _finding(rule: str, title: str, status: Status, message: str,
             classification: FindingClassification = FindingClassification.DETERMINISTIC,
             evidence: Mapping[str, Any] | None = None, pages: tuple[int, ...] = ()) -> Finding:
    return Finding(rule, title, status, classification, message, evidence or {}, pages)


def _bool(part: PartInput, name: str) -> bool | None:
    val = getattr(part, name)
    if val is None:
        val = part.attributes.get(name)
    return val if isinstance(val, bool) else None


class DFMAEvaluator:
    """Evaluate a general product description without family-specific assumptions."""

    def evaluate(self, design: DesignInput | Mapping[str, Any]) -> EvaluationResult:
        d = coerce_design(design)
        findings: list[Finding] = []
        findings.extend(self._design_reasoning(d))
        findings.extend(self._part_count(d))
        findings.extend(self._tolerance(d))
        findings.extend(self._materials_process(d))
        findings.extend(self._assembly(d))
        findings.extend(self._thread_engagement(d))
        findings.extend(self._handling(d))
        findings.extend(self._interconnect_service(d))
        findings.extend(self._automation(d))
        min_count = self._theoretical_min_count(d)
        efficiency = self._manual_efficiency(d, min_count)
        if efficiency is not None:
            status = Status.NOT_EVALUATED
            message = f"Manual efficiency is {efficiency:.4f}; no acceptance threshold was supplied."
            if d.manual_efficiency_min is not None:
                status = Status.PASS if efficiency >= d.manual_efficiency_min else Status.FAIL
                message = (
                    f"Manual efficiency is {efficiency:.4f} against the supplied "
                    f"minimum {d.manual_efficiency_min:.4f}."
                )
            findings.append(_finding("manual_efficiency", "Manual assembly efficiency", status,
                message, FindingClassification.MEASUREMENT_BACKED,
                {"N_min": min_count, "T_total_s": sum((o.handling_time_s or 0) + (o.insertion_time_s or 0) for o in d.operations),
                 "time_evidence_refs": [o.time_evidence_ref for o in d.operations]}, (6,)))
        elif d.operations:
            findings.append(_finding("manual_efficiency", "Manual assembly efficiency", Status.NOT_EVALUATED,
                "Requires genuine positive handling and insertion times for every operation; no times were inferred.",
                FindingClassification.DETERMINISTIC, {}, (6,)))
        overall = self._overall_status(findings)
        return EvaluationResult(overall, tuple(findings), min_count, efficiency,
                                {"part_count": sum(p.quantity for p in d.parts),
                                 "operation_count": len(d.operations), "finding_count": len(findings)})

    def _part_count(self, d: DesignInput) -> list[Finding]:
        out: list[Finding] = []
        if not d.parts:
            out.append(_finding("part_count", "Minimum necessary part count", Status.NOT_EVALUATED,
                "No parts supplied.", FindingClassification.DETERMINISTIC, pages=(4,)))
            return out
        n = sum(p.quantity for p in d.parts)
        nmin = self._theoretical_min_count(d)
        minimum_evidenced = bool(
            d.theoretical_min_part_count_evidence_ref
            or all(part.evidence_ref for part in d.parts)
        )
        status = (
            Status.PASS
            if nmin is not None and n == nmin and minimum_evidenced
            else Status.NOT_EVALUATED
            if nmin is None or n == nmin
            else Status.WARNING
        )
        msg = f"{n} part instances; theoretical minimum is {nmin}." if nmin is not None else "A theoretical minimum was not supplied or derivable."
        out.append(_finding("part_count", "Minimum necessary part count", status, msg,
            FindingClassification.DETERMINISTIC,
            {"actual": n, "theoretical_minimum": nmin,
             "evidence_ref": d.theoretical_min_part_count_evidence_ref,
             "part_evidence_refs": [part.evidence_ref for part in d.parts]}, (4,)))
        qnames = (("relative_motion_required", "relative motion"),
                  ("fundamentally_different_material_required", "different material"),
                  ("separate_for_assembly_or_service", "assembly/service separation"))
        for attr, label in qnames:
            vals = [_bool(p, attr) for p in d.parts]
            if any(v is None for v in vals):
                out.append(_finding(f"boothroyd_{attr}", f"Boothroyd question: {label}", Status.NOT_EVALUATED,
                    "Provide an explicit yes/no answer for every part.", FindingClassification.DETERMINISTIC, pages=(8,)))
            else:
                required = sum(bool(v) for v in vals)
                evidenced = all(part.evidence_ref for part in d.parts)
                status = (
                    Status.PASS
                    if required == 0 and evidenced
                    else Status.NOT_EVALUATED
                    if required == 0
                    else Status.WARNING
                )
                out.append(_finding(f"boothroyd_{attr}", f"Boothroyd question: {label}", status,
                    f"{required} part(s) require {label}.", FindingClassification.DETERMINISTIC,
                    {"required_parts": required,
                     "evidence_refs": [part.evidence_ref for part in d.parts]}, (8,)))
        return out

    def _theoretical_min_count(self, d: DesignInput) -> int | None:
        if d.theoretical_min_part_count is not None and d.theoretical_min_part_count > 0:
            return int(d.theoretical_min_part_count)
        if not d.parts:
            return None
        # A part with any affirmative Boothroyd answer must remain separate;
        # all combineable parts can be represented by one multifunctional body.
        flags = [(_bool(p, "relative_motion_required"), _bool(p, "fundamentally_different_material_required"),
                  _bool(p, "separate_for_assembly_or_service")) for p in d.parts]
        if any(any(v is None for v in row) for row in flags):
            return None
        required = sum(p.quantity for p, row in zip(d.parts, flags) if any(row))
        combineable = sum(1 for _part, row in zip(d.parts, flags) if not any(row))
        return required + (1 if combineable else 0)

    def _design_reasoning(self, d: DesignInput) -> list[Finding]:
        """Check that design and manufacturing decisions were considered together."""
        refs = d.metadata.get("simultaneous_reasoning_evidence_ref")
        if refs:
            return [_finding("simultaneous_design_manufacturing", "Simultaneous design/manufacturing reasoning", Status.PASS,
                "Design and manufacturing evidence are linked.", FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED,
                {"evidence_ref": refs}, (1,))]
        if d.metadata.get("manufacturing_considerations") or d.metadata.get("design_considerations"):
            return [_finding("simultaneous_design_manufacturing", "Simultaneous design/manufacturing reasoning", Status.WARNING,
                "Considerations are declared but no explicit evidence reference links them.", FindingClassification.HEURISTIC,
                {}, (1,))]
        return [_finding("simultaneous_design_manufacturing", "Simultaneous design/manufacturing reasoning", Status.NOT_EVALUATED,
            "Provide an evidence reference showing concurrent design/manufacturing review.", FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED,
            {}, (1,))]

    def _tolerance(self, d: DesignInput) -> list[Finding]:
        out: list[Finding] = []
        for p in d.parts:
            t = p.tolerance
            if t is None:
                out.append(_finding(f"functional_tolerance:{p.id}", "Widest functional tolerance", Status.NOT_EVALUATED,
                    f"No functional tolerance supplied for {p.id}.", FindingClassification.DETERMINISTIC, pages=(3,)))
                continue
            if t.capability is None or t.width is None:
                out.append(_finding(f"functional_tolerance:{p.id}", "Widest functional tolerance", Status.NOT_EVALUATED,
                    f"Tolerance for {p.id} lacks both capability and bilateral limits.", FindingClassification.DETERMINISTIC, pages=(3,)))
                continue
            satisfies = t.width >= t.capability
            status = (
                Status.PASS
                if satisfies and t.evidence_ref
                else Status.NOT_EVALUATED
                if satisfies
                else Status.FAIL
            )
            out.append(_finding(f"functional_tolerance:{p.id}", "Widest functional tolerance", status,
                f"Functional width {t.width:g} versus process capability {t.capability:g}.",
                FindingClassification.MEASUREMENT_BACKED if t.evidence_ref else FindingClassification.DETERMINISTIC,
                {"width": t.width, "capability": t.capability, "evidence_ref": t.evidence_ref}, (3,)))
        for stack in d.tolerance_stacks:
            total = sum(abs(v) for v in stack.members)
            if not stack.members:
                out.append(_finding(f"tolerance_stack:{stack.name}", "Tolerance stack", Status.NOT_EVALUATED,
                    "No stack members supplied.", FindingClassification.DETERMINISTIC, pages=(2,)))
            elif stack.required_max is None and stack.required_min is None:
                out.append(_finding(f"tolerance_stack:{stack.name}", "Tolerance stack", Status.NOT_EVALUATED,
                    "Required stack limits are missing.", FindingClassification.DETERMINISTIC, {"worst_case_sum": total}, (2,)))
            else:
                upper = stack.required_max is None or total <= stack.required_max
                lower = stack.required_min is None or total >= stack.required_min
                satisfies = upper and lower
                status = (
                    Status.PASS
                    if satisfies and stack.evidence_ref
                    else Status.NOT_EVALUATED
                    if satisfies
                    else Status.FAIL
                )
                out.append(_finding(f"tolerance_stack:{stack.name}", "Tolerance stack", status,
                    f"Worst-case stack magnitude is {total:g}.",
                    FindingClassification.MEASUREMENT_BACKED if stack.evidence_ref else FindingClassification.DETERMINISTIC,
                    {"worst_case_sum": total, "required_min": stack.required_min, "required_max": stack.required_max, "evidence_ref": stack.evidence_ref}, (2,)))
        return out

    def _materials_process(self, d: DesignInput) -> list[Finding]:
        out: list[Finding] = []
        interaction_ref = d.metadata.get("material_geometry_process_evidence_ref")
        interaction_fields = bool(d.parts) and all(
            p.material is not None and p.geometry is not None and p.process is not None and p.tolerance is not None
            for p in d.parts
        )
        out.append(_finding("material_geometry_tolerance_process", "Material/geometry/tolerance/process interaction",
            Status.PASS if interaction_fields and interaction_ref else Status.NOT_EVALUATED,
            "Material, geometry, tolerance, and process inputs are jointly declared." if interaction_fields else
            "Material, geometry, tolerance, and process evidence is incomplete.",
            FindingClassification.MEASUREMENT_BACKED if interaction_ref else FindingClassification.DETERMINISTIC,
            {"evidence_ref": interaction_ref}, (2,)))
        for p in d.parts:
            if p.material_standard is None:
                out.append(_finding(f"standard_material:{p.id}", "Standard/common material", Status.NOT_EVALUATED,
                    f"Standard status for {p.id}'s material is missing.", FindingClassification.DETERMINISTIC, pages=(3,)))
            else:
                status = (
                    Status.PASS
                    if p.material_standard and p.evidence_ref
                    else Status.NOT_EVALUATED
                    if p.material_standard
                    else Status.WARNING
                )
                out.append(_finding(f"standard_material:{p.id}", "Standard/common material", status,
                    "Material is standard/common." if p.material_standard else "Material is non-standard; justify the choice.",
                    FindingClassification.DETERMINISTIC,
                    {"evidence_ref": p.evidence_ref}, (3,)))
            if p.process_capability_tolerance is not None and p.tolerance and p.tolerance.width is not None:
                ok = p.tolerance.width >= p.process_capability_tolerance
                has_evidence = bool(p.evidence_ref or p.tolerance.evidence_ref)
                status = Status.PASS if ok and has_evidence else Status.NOT_EVALUATED if ok else Status.FAIL
                out.append(_finding(f"process_capability:{p.id}", "Process capability", status,
                    f"Specified tolerance width {p.tolerance.width:g} versus process capability {p.process_capability_tolerance:g}.",
                    FindingClassification.MEASUREMENT_BACKED if p.evidence_ref or p.tolerance.evidence_ref else FindingClassification.DETERMINISTIC,
                    {"evidence_refs": [p.evidence_ref, p.tolerance.evidence_ref]}, (2,)))
            elif p.process is not None:
                out.append(_finding(f"process_capability:{p.id}", "Process capability", Status.NOT_EVALUATED,
                    "Process is named but capability data is missing.", FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED, pages=(2,)))
            complexity = p.attributes.get("fabrication_complexity")
            if p.geometry is None or p.process is None or complexity is None:
                out.append(_finding(f"geometry_process:{p.id}", "Geometry/process complexity", Status.NOT_EVALUATED,
                    "Geometry, process, and fabrication-complexity evidence are required.", FindingClassification.HEURISTIC, pages=(2,)))
            else:
                level = str(complexity).lower()
                acceptable = level not in {"high", "complex", "difficult"}
                out.append(_finding(f"geometry_process:{p.id}", "Geometry/process complexity",
                    Status.PASS if acceptable and p.evidence_ref else
                    Status.NOT_EVALUATED if acceptable else Status.WARNING,
                    f"Geometry/process complexity is {complexity}.", FindingClassification.HEURISTIC,
                    {"evidence_ref": p.evidence_ref}, (2,)))
        if d.materials:
            nonstandard = [m.name for m in d.materials if m.standard is False]
            fully_evidenced = all(material.evidence_ref for material in d.materials)
            out.append(_finding("material_variety", "Material variety",
                Status.WARNING if nonstandard else Status.PASS if fully_evidenced else Status.NOT_EVALUATED,
                f"{len(nonstandard)} non-standard material(s).", FindingClassification.DETERMINISTIC,
                {"nonstandard": nonstandard,
                 "evidence_refs": [material.evidence_ref for material in d.materials]}, (3,)))
        costs = [p.unit_cost for p in d.parts]
        volumes = [p.volume for p in d.parts]
        if d.target_volume is not None and d.target_cost is not None and all(v is not None for v in costs + volumes):
            total_volume = sum(float(v) * max(1, p.quantity) for p, v in zip(d.parts, volumes))
            total_cost = sum(float(c) * max(1, p.quantity) for p, c in zip(d.parts, costs))
            fits = total_volume >= d.target_volume and total_cost <= d.target_cost
            has_evidence = bool(
                d.metadata.get("volume_cost_evidence_ref")
                or all(p.evidence_ref for p in d.parts)
            )
            out.append(_finding("volume_cost_fit", "Volume/cost/process interaction",
                Status.PASS if fits and has_evidence else Status.NOT_EVALUATED if fits else Status.WARNING,
                f"Estimated volume {total_volume:g} and unit cost {total_cost:g} against targets.",
                FindingClassification.MEASUREMENT_BACKED if d.metadata.get("volume_cost_evidence_ref") or any(p.evidence_ref for p in d.parts) else FindingClassification.DETERMINISTIC,
                {"volume": total_volume, "cost": total_cost, "target_volume": d.target_volume, "target_cost": d.target_cost,
                 "evidence_ref": d.metadata.get("volume_cost_evidence_ref")}, (2, 4)))
        else:
            out.append(_finding("volume_cost_fit", "Volume/cost/process interaction", Status.NOT_EVALUATED,
                "Target volume/cost and per-part values are required; no values were inferred.",
                FindingClassification.DETERMINISTIC, pages=(2, 4)))
        return out

    def _assembly(self, d: DesignInput) -> list[Finding]:
        out: list[Finding] = []
        standard_values = [p.standard_part for p in d.parts]
        hardware_values = [p.standard_hardware for p in d.parts if p.is_fastener is True]
        if standard_values and all(value is not None for value in standard_values + hardware_values):
            all_standard = all(value is True for value in standard_values + hardware_values)
            has_evidence = all(part.evidence_ref for part in d.parts)
            out.append(_finding("standard_common_parts_hardware", "Standard/common parts and hardware",
                Status.PASS if all_standard and has_evidence else Status.NOT_EVALUATED if all_standard else Status.WARNING,
                "Standard-part and hardware choices are declared.", FindingClassification.DETERMINISTIC,
                {"evidence_refs": [part.evidence_ref for part in d.parts]}, (3,)))
        else:
            out.append(_finding("standard_common_parts_hardware", "Standard/common parts and hardware", Status.NOT_EVALUATED,
                "Standard-part and hardware evidence is missing.", FindingClassification.HEURISTIC, {}, (3,)))
        fasteners = [
            part
            for part in d.parts
            if part.is_fastener is True or part.fastener_type is not None
        ]
        if fasteners:
            kinds = sorted({p.fastener_type for p in fasteners if p.fastener_type})
            complete = all(part.fastener_type for part in fasteners)
            out.append(_finding("fastener_variety", "Fastener variety",
                Status.PASS if complete and len(kinds) <= 1 else
                Status.NOT_EVALUATED if not complete else Status.WARNING,
                f"{len(kinds)} fastener type(s) used.", FindingClassification.DETERMINISTIC, {"types": kinds}, (11,)))
        elif d.parts and all(part.is_fastener is False for part in d.parts):
            out.append(_finding("fastener_variety", "Fastener variety", Status.NOT_APPLICABLE, "No fasteners identified.", pages=(11,)))
        else:
            out.append(_finding("fastener_variety", "Fastener variety", Status.NOT_EVALUATED,
                "Fastener presence or type is missing.", FindingClassification.DETERMINISTIC, pages=(11,)))
        part_types = sorted({p.name or p.id for p in d.parts})
        if not d.parts:
            part_type_status = Status.NOT_EVALUATED
        elif len(part_types) == 1:
            part_type_status = Status.PASS
        elif d.max_part_types is None:
            part_type_status = Status.NOT_EVALUATED
        else:
            part_type_status = (
                Status.PASS if len(part_types) <= d.max_part_types else Status.WARNING
            )
        out.append(_finding("part_type_variety", "Part-type variety",
            part_type_status,
            "No parts supplied." if not d.parts else f"{len(part_types)} distinct part type(s) identified.",
            FindingClassification.DETERMINISTIC,
            {"types": part_types}, (11,)))
        evidence = [
            (
                part.attributes.get("unnecessary_fastener"),
                part.attributes.get("unnecessary_adjustment"),
            )
            for part in d.parts
        ]
        unnecessary = [part.id for part, flags in zip(d.parts, evidence) if any(flag is True for flag in flags)]
        complete = bool(evidence) and all(all(flag is not None for flag in flags) for flags in evidence)
        elimination_evidenced = complete and all(part.evidence_ref for part in d.parts)
        out.append(_finding("unnecessary_fasteners_adjustments", "Unnecessary fastener/adjustment elimination",
            Status.FAIL if unnecessary else Status.PASS if elimination_evidenced else Status.NOT_EVALUATED,
            f"{len(unnecessary)} unnecessary fastening/adjustment item(s) identified." if complete or unnecessary else "Explicit elimination evidence is missing.",
            FindingClassification.HEURISTIC,
            {"items": unnecessary,
             "evidence_refs": [part.evidence_ref for part in d.parts]}, (12,)))
        checks = (("multifunctional", "Multifunctional/near-net-shape part", (11,)), ("near_net_shape", "Near-net-shape part", (11,)),
                  ("self_locating", "Self-locating alignment", (12,)), ("lead_in_chamfer", "Lead-ins/chamfers", (12,)),
                  ("access_visibility", "Access and visibility", (13,)), ("gravity_assisted", "Gravity-assisted assembly", (15,)),
                  ("single_axis_assembly", "Single-axis assembly", (15,)), ("mistake_proofed", "Mistake-proofing", (14,)),
                  ("symmetric", "Symmetry/orientation", (15,)), ("emphasized_asymmetry", "Emphasized asymmetry", (15,)))
        for attr, title, pages in checks:
            vals = [_bool(p, attr) for p in d.parts]
            if not vals or all(v is None for v in vals):
                out.append(_finding(attr, title, Status.NOT_EVALUATED, "Evidence is missing.", FindingClassification.HEURISTIC, pages=pages))
            elif any(v is None for v in vals):
                out.append(_finding(attr, title, Status.NOT_EVALUATED,
                    "Evidence is missing for one or more parts.", FindingClassification.HEURISTIC, pages=pages))
            elif all(v is True for v in vals):
                evidenced = all(part.evidence_ref for part in d.parts)
                out.append(_finding(
                    attr,
                    title,
                    Status.PASS if evidenced else Status.NOT_EVALUATED,
                    "All applicable parts satisfy this criterion."
                    if evidenced
                    else "The criterion is declared satisfied but evidence is missing.",
                    FindingClassification.HEURISTIC,
                    {"evidence_refs": [part.evidence_ref for part in d.parts]},
                    pages=pages,
                ))
            elif any(v is True for v in vals):
                out.append(_finding(attr, title, Status.WARNING, "Criterion is only partially addressed.", FindingClassification.HEURISTIC, pages=pages))
            else:
                out.append(_finding(attr, title, Status.WARNING, "Criterion is not addressed.", FindingClassification.HEURISTIC, pages=pages))
        return out

    def _thread_engagement(self, d: DesignInput) -> list[Finding]:
        out: list[Finding] = []
        for part in d.parts:
            if part.is_fastener is not True and part.fastener_type is None:
                continue
            designation = part.thread_designation or part.fastener_type
            inputs = {
                "thread_designation": designation,
                "thread_engagement_mm": part.thread_engagement_mm,
                "bolt_yield_strength_mpa": part.bolt_yield_strength_mpa,
                "mating_material_shear_strength_mpa": (
                    part.mating_material_shear_strength_mpa
                ),
            }
            missing = [name for name, value in inputs.items() if value is None]
            rule_id = f"thread_engagement:{part.id}"
            if missing:
                out.append(
                    _finding(
                        rule_id,
                        "Thread engagement",
                        Status.NOT_EVALUATED,
                        "Thread engagement requires explicit designation, engagement, "
                        "bolt yield strength, and mating-material shear strength; no "
                        "values were inferred.",
                        FindingClassification.DETERMINISTIC,
                        {
                            "part_id": part.id,
                            "designation": designation,
                            "missing_inputs": missing,
                        },
                    )
                )
                continue
            assert designation is not None
            assert part.thread_engagement_mm is not None
            assert part.bolt_yield_strength_mpa is not None
            assert part.mating_material_shear_strength_mpa is not None
            try:
                result = analyze_thread_engagement(
                    designation,
                    engagement=Length(part.thread_engagement_mm, "mm"),
                    bolt_yield_strength=Stress(part.bolt_yield_strength_mpa, "MPa"),
                    mating_material_shear_strength=Stress(
                        part.mating_material_shear_strength_mpa,
                        "MPa",
                    ),
                )
            except (EngineeringReferenceLookupError, ThreadGeometryUnavailableError) as exc:
                out.append(
                    _finding(
                        rule_id,
                        "Thread engagement",
                        Status.UNAVAILABLE,
                        f"Thread engagement is unavailable: {exc}",
                        FindingClassification.DETERMINISTIC,
                        {
                            "part_id": part.id,
                            "designation": designation,
                            "fallback_used": False,
                            "error_type": type(exc).__name__,
                        },
                    )
                )
                continue
            except (TypeError, ValueError) as exc:
                out.append(
                    _finding(
                        rule_id,
                        "Thread engagement",
                        Status.EXECUTION_ERROR,
                        f"Explicit thread engagement inputs are invalid: {exc}",
                        FindingClassification.DETERMINISTIC,
                        {
                            "part_id": part.id,
                            "designation": designation,
                            "fallback_used": False,
                            "error_type": type(exc).__name__,
                        },
                    )
                )
                continue

            validation_evidence = [
                reference.validation_evidence.value for reference in result.references
            ]
            weak_validation = (
                ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA.value
                in validation_evidence
            )
            strips_first = result.governing_failure == "internal_thread_strip"
            status = Status.WARNING if strips_first else Status.NOT_EVALUATED
            outcome = (
                "the worked calculation predicts internal-thread stripping before "
                "bolt yield"
                if strips_first
                else "the worked calculation predicts bolt yield governs before "
                "internal-thread stripping"
            )
            out.append(
                _finding(
                    rule_id,
                    "Thread engagement",
                    status,
                    f"{outcome}; this is not an authoritative acceptance decision "
                    "because no safety factor is applied and the formula validation "
                    "evidence is carried through explicitly.",
                    FindingClassification.DETERMINISTIC,
                    {
                        "part_id": part.id,
                        "designation": result.designation,
                        "provided_engagement_mm": (
                            result.provided_engagement.millimetres
                        ),
                        "minimum_engagement_for_bolt_yield_mm": (
                            result.minimum_engagement_for_bolt_yield.millimetres
                        ),
                        "bolt_yield_load_n": result.bolt_yield_load.newtons,
                        "internal_thread_strip_load_n": (
                            result.internal_thread_strip_load.newtons
                        ),
                        "governing_failure": result.governing_failure,
                        "validation_evidence": validation_evidence,
                        "weak_validation_evidence": weak_validation,
                        "authoritative": False,
                        "reference_fact_ids": list(result.reference_fact_ids),
                        "references": [
                            {
                                "title": reference.title,
                                "url": reference.url,
                                "locator": reference.locator,
                                "validation_evidence": (
                                    reference.validation_evidence.value
                                ),
                            }
                            for reference in result.references
                        ],
                        "assumptions": list(result.assumptions),
                    },
                )
            )
        return out

    def _handling(self, d: DesignInput) -> list[Finding]:
        out: list[Finding] = []
        vals = (("nests_or_tangles", "Nesting/tangling", (14,)), ("sharp_edges", "Sharp-edge safety", (14,)),
                ("worker_safe", "Worker safety", (14,)))
        for attr, title, pages in vals:
            observed = [_bool(p, attr) for p in d.parts]
            if not observed or all(v is None for v in observed):
                out.append(_finding(attr, title, Status.NOT_EVALUATED, "Handling evidence is missing.", FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED, pages=pages))
            elif any(v is None for v in observed):
                out.append(_finding(attr, title, Status.NOT_EVALUATED,
                    "Handling evidence is missing for one or more parts.", FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED, pages=pages))
            elif attr in {"nests_or_tangles", "sharp_edges"}:
                bad = sum(v is True for v in observed)
                evidenced = all(part.evidence_ref for part in d.parts)
                out.append(_finding(attr, title,
                    Status.FAIL if bad and attr == "nests_or_tangles" else
                    Status.WARNING if bad else
                    Status.PASS if evidenced else Status.NOT_EVALUATED,
                    f"{bad} part(s) have the concern.",
                    FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED,
                    {"evidence_refs": [part.evidence_ref for part in d.parts]}, pages))
            else:
                positive = all(v is True for v in observed)
                evidenced = all(part.evidence_ref for part in d.parts)
                out.append(_finding(attr, title,
                    Status.PASS if positive and evidenced else Status.NOT_EVALUATED if positive else Status.WARNING,
                    "All parts have positive handling evidence." if positive and evidenced else
                    "Handling is declared acceptable but evidence is missing." if positive else
                    "Some parts need handling review.",
                    FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED,
                    {"evidence_refs": [part.evidence_ref for part in d.parts]}, pages))
        masses = [p.mass_kg for p in d.parts if p.mass_kg is not None]
        if masses:
            has_evidence = all(part.evidence_ref for part in d.parts if part.mass_kg is not None)
            within_limit = (
                d.handling_mass_limit_kg is not None
                and max(masses) <= d.handling_mass_limit_kg
            )
            status = Status.NOT_EVALUATED
            if d.handling_mass_limit_kg is not None:
                status = (
                    Status.PASS if within_limit and has_evidence else
                    Status.NOT_EVALUATED if within_limit else Status.WARNING
                )
            out.append(_finding("mass_handling", "Mass and handling",
                status,
                f"Maximum specified part mass is {max(masses):g} kg.",
                FindingClassification.MEASUREMENT_BACKED if has_evidence else FindingClassification.DETERMINISTIC,
                {"max_mass_kg": max(masses), "limit_kg": d.handling_mass_limit_kg,
                 "evidence_refs": [
                     part.evidence_ref for part in d.parts if part.mass_kg is not None
                 ]}, (14,)))
        else:
            out.append(_finding("mass_handling", "Mass and handling", Status.NOT_EVALUATED,
                "Measured part masses and handling limits are missing.",
                FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED, pages=(14,)))
        return out

    def _interconnect_service(self, d: DesignInput) -> list[Finding]:
        out: list[Finding] = []
        flex = [p for p in d.parts if p.flex_interconnect is not None]
        if flex:
            has_flex = any(part.flex_interconnect for part in flex)
            evidenced = all(part.connector_evidence_ref for part in flex)
            out.append(_finding("flex_interconnects", "Robust connectors",
                Status.WARNING if has_flex else Status.PASS if evidenced else Status.NOT_EVALUATED,
                f"{sum(bool(p.flex_interconnect) for p in flex)} flexible interconnect(s) identified.",
                FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED,
                {"evidence_refs": [p.connector_evidence_ref for p in flex]}, ()))
        else:
            out.append(_finding("flex_interconnects", "Robust connectors", Status.NOT_EVALUATED, "Connector evidence is missing.", FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED, pages=()))
        connector = out[-1]
        out.append(_finding("robust_connectors", "Robust connector evidence", connector.status, connector.message,
            connector.classification, connector.evidence, connector.source_pages))
        for attr, title in (("modular", "Modularity"), ("serviceable", "Service access"), ("disassemblable", "Disassembly"), ("repairable", "Repairability")):
            vals = [_bool(p, attr) for p in d.parts]
            if vals and any(v is None for v in vals):
                out.append(_finding(attr, title, Status.NOT_EVALUATED,
                    "Lifecycle evidence is missing for one or more parts.", FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED, pages=()))
            elif vals and any(v is not None for v in vals):
                positive = all(v is True for v in vals if v is not None)
                evidenced = all(part.evidence_ref for part in d.parts)
                out.append(_finding(attr, title,
                    Status.PASS if positive and evidenced else Status.NOT_EVALUATED if positive else Status.WARNING,
                    "Lifecycle evidence supplied.", FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED,
                    {"evidence_refs": [part.evidence_ref for part in d.parts]}, ()))
            else:
                out.append(_finding(attr, title, Status.NOT_EVALUATED, "Lifecycle evidence is missing.", FindingClassification.HUMAN_PROCESS_EVIDENCE_REQUIRED, pages=()))
        return out

    def _automation(self, d: DesignInput) -> list[Finding]:
        vals = [(_bool(p, "gripper_suitable"), _bool(p, "fixture_suitable")) for p in d.parts]
        if not vals or any(v is None for row in vals for v in row):
            return [_finding("automation_handling", "Automation/gripper/fixture suitability", Status.NOT_EVALUATED,
                "Explicit gripper and fixture suitability is required.", FindingClassification.HEURISTIC, pages=(5,))]
        ok = all(a and b for a, b in vals)
        evidenced = all(part.evidence_ref for part in d.parts)
        return [_finding("automation_handling", "Automation/gripper/fixture suitability",
            Status.PASS if ok and evidenced else Status.NOT_EVALUATED if ok else Status.WARNING,
            "All parts are automation-suitable." if ok and evidenced else
            "Suitability is declared but evidence is missing." if ok else
            "One or more parts need automation review.", FindingClassification.HEURISTIC,
            {"evidence_refs": [part.evidence_ref for part in d.parts]}, (5,))]

    def _manual_efficiency(self, d: DesignInput, nmin: int | None) -> float | None:
        if nmin is None or nmin <= 0 or not d.operations:
            return None
        times: list[float] = []
        for op in d.operations:
            if (
                op.handling_time_s is None
                or op.insertion_time_s is None
                or not op.time_evidence_ref
            ):
                return None
            if op.handling_time_s <= 0 or op.insertion_time_s <= 0:
                return None
            times.extend((op.handling_time_s, op.insertion_time_s))
        total = sum(times)
        return 3 * nmin / total if total > 0 else None

    @staticmethod
    def _overall_status(findings: list[Finding]) -> Status:
        if any(f.status == Status.EXECUTION_ERROR for f in findings):
            return Status.EXECUTION_ERROR
        if any(f.status == Status.FAIL for f in findings):
            return Status.FAIL
        if any(f.status == Status.UNAVAILABLE for f in findings):
            return Status.UNAVAILABLE
        if any(f.status == Status.NOT_EVALUATED for f in findings):
            return Status.NOT_EVALUATED
        if any(f.status == Status.WARNING for f in findings):
            return Status.WARNING
        return Status.PASS


def evaluate(design: DesignInput | Mapping[str, Any]) -> EvaluationResult:
    return DFMAEvaluator().evaluate(design)


def evaluate_dfma(design: DesignInput | Mapping[str, Any]) -> EvaluationResult:
    return evaluate(design)
