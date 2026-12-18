"""Noun-agnostic mechanical project planning."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from dataclasses import dataclass
from datetime import UTC, datetime

from design_state import (
    ConflictRecord,
    DesignEdge,
    DesignGraph,
    DesignNode,
    EngineeringTaskRecord,
    FactClassification,
    GeometryTaskRecord,
    ParameterRecord,
    Provenance,
    RequirementRecord,
    UniversalDesignSpec,
    UniversalProjectState,
    VerificationCriterionRecord,
    WorkState,
    content_sha256,
    normalize_quantity,
)
from model_router.clients.zai_client import ZAIHTTPError
from model_router.router import (
    BudgetExceeded,
    Model,
    Router,
    resolved_text_provider,
)
from model_router.structured import StructuredOutputError, complete_json
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .universal_prompt import (
    UNIVERSAL_PLANNER_PROMPT_HASH,
    UNIVERSAL_PLANNER_PROMPT_ID,
    UNIVERSAL_PLANNER_PROMPT_VERSION,
    UNIVERSAL_PLANNER_TOOL_CONTRACT_VERSION,
    build_dimension_classification_prompt,
    build_universal_prompt,
)
from .engineering_program import build_engineering_program


class ProposedNode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    node_type: str
    name: str
    parent_key: str | None = None
    endpoint_keys: list[str] = Field(default_factory=list, max_length=2)
    relationship_type: str | None = None
    requirement_terms: list[str] = Field(default_factory=list, max_length=16)
    # How many times this part appears. One definition, many occurrences: asked for
    # a V8 short block the model named a piston, a rod, a wrist pin and a
    # compression ring correctly and returned one of each, because there was no
    # field here in which eight could be written. Silence still means one, so every
    # decomposition that predates this keeps its meaning. The upper bound is a
    # decomposition sanity limit rather than an engineering one -- a count past it
    # is a runaway answer, not a bill of materials.
    quantity: int = Field(default=1, ge=1, le=64)


class ProposedTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    task_type: str
    target_node_keys: list[str]
    dependencies: list[str] = Field(default_factory=list)
    method: str


class ProposedDimensionAssignment(BaseModel):
    """One cited model proposal for a host-parsed dimensional quantity."""

    model_config = ConfigDict(extra="forbid")
    quantity_text: str = Field(min_length=1, max_length=64)
    evidence_text: str = Field(min_length=1, max_length=512)
    feature_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{0,63}$")
    role: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{0,63}$")
    unresolved_reason: str | None = Field(default=None, min_length=1, max_length=256)

    @model_validator(mode="after")
    def _classified_or_unresolved(self) -> "ProposedDimensionAssignment":
        classified = self.feature_id is not None and self.role is not None
        unresolved = (
            self.feature_id is None and self.role is None and self.unresolved_reason is not None
        )
        if not (classified or unresolved):
            raise ValueError(
                "dimension assignment must provide feature_id and role, or only unresolved_reason"
            )
        if classified and self.unresolved_reason is not None:
            raise ValueError("classified dimension assignment cannot also be unresolved")
        return self


class DimensionAssignmentProposal(BaseModel):
    """Small structured boundary for domain-neutral dimension classification."""

    model_config = ConfigDict(extra="forbid")
    dimension_assignments: list[ProposedDimensionAssignment] = Field(max_length=128)


class UniversalPlanProposal(BaseModel):
    """Strict boundary for untrusted planner output."""

    model_config = ConfigDict(extra="forbid")
    summary: str
    nodes: list[ProposedNode]
    requirements: list[str]
    tasks: list[ProposedTask]
    dimension_assignments: list[ProposedDimensionAssignment] = Field(
        default_factory=list,
        max_length=128,
    )
    blocking_questions: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    next_action: str

    @model_validator(mode="after")
    def _references(self) -> "UniversalPlanProposal":
        node_keys = [node.key for node in self.nodes]
        task_keys = [task.key for task in self.tasks]
        if len(node_keys) != len(set(node_keys)) or len(task_keys) != len(set(task_keys)):
            raise ValueError("proposal IDs must be unique")
        known_nodes, known_tasks = set(node_keys), set(task_keys)
        project = next((node for node in self.nodes if node.key == "project"), None)
        if project is None or project.node_type != "project" or project.parent_key is not None:
            raise ValueError("proposal must contain a project root")
        if not self.requirements:
            raise ValueError("proposal must contain at least one requirement")
        if not any(requirement.strip() for requirement in self.requirements):
            raise ValueError("proposal must contain at least one non-blank requirement")
        if not any(task.task_type == "requirement_verification" for task in self.tasks):
            raise ValueError("proposal must contain at least one requirement_verification task")
        nodes_by_key = {node.key: node for node in self.nodes}
        for node in self.nodes:
            if node.parent_key not in known_nodes | {None} or node.parent_key == node.key:
                raise ValueError(f"invalid parent for {node.key}")
            if node.endpoint_keys:
                if node.node_type != "interface" or len(node.endpoint_keys) != 2:
                    raise ValueError(
                        f"{node.key} endpoint_keys require one two-ended interface node"
                    )
                if len(set(node.endpoint_keys)) != 2:
                    raise ValueError(f"{node.key} interface endpoints must be distinct")
                if set(node.endpoint_keys) - known_nodes:
                    raise ValueError(f"{node.key} interface targets unknown nodes")
                if any(nodes_by_key[key].node_type != "part" for key in node.endpoint_keys):
                    raise ValueError(f"{node.key} interface endpoints must be part nodes")
                if not node.relationship_type or not node.relationship_type.strip():
                    raise ValueError(f"{node.key} interface requires a relationship_type")
            elif node.relationship_type is not None:
                raise ValueError(f"{node.key} relationship_type requires interface endpoints")
        for task in self.tasks:
            if set(task.target_node_keys) - known_nodes:
                raise ValueError(f"{task.key} targets unknown nodes")
            if set(task.dependencies) - known_tasks:
                raise ValueError(f"{task.key} has unknown dependencies")
            if len(task.target_node_keys) != len(set(task.target_node_keys)):
                raise ValueError(f"{task.key} contains duplicate target nodes")
            if len(task.dependencies) != len(set(task.dependencies)):
                raise ValueError(f"{task.key} contains duplicate dependencies")
        _assert_proposal_acyclic(
            {
                node.key: [node.parent_key] if node.parent_key is not None else []
                for node in self.nodes
            },
            label="proposal node parent",
        )
        _assert_proposal_acyclic(
            {task.key: task.dependencies for task in self.tasks},
            label="proposal task dependency",
        )
        return self


def _assert_proposal_acyclic(dependencies: dict[str, list[str]], *, label: str) -> None:
    remaining = {key: set(values) for key, values in dependencies.items()}
    while remaining:
        ready = {key for key, values in remaining.items() if not values}
        if not ready:
            raise ValueError(f"{label} graph contains a cycle")
        remaining = {key: values - ready for key, values in remaining.items() if key not in ready}


class NormalizedParameterInput(BaseModel):
    """One caller-supplied quantity with checked source and canonical values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    value_si: float
    unit: str = Field(min_length=1, max_length=32)
    source_value: float

    @field_validator("value_si", "source_value", mode="before")
    @classmethod
    def _strict_number(cls, value: object) -> object:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("structured parameter values must be numeric")
        return value

    @field_validator("unit")
    @classmethod
    def _normalized_unit(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("structured parameter unit must not be blank")
        return normalized

    @model_validator(mode="after")
    def _normalized_value_matches_source(self) -> "NormalizedParameterInput":
        values = (self.value_si, self.source_value)
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or abs(value) > 1.0e12
            for value in values
        ):
            raise ValueError("structured parameter values must be finite bounded numbers")
        source = normalize_quantity(float(self.source_value), self.unit)
        if not math.isclose(
            float(self.value_si),
            source.value,
            rel_tol=1.0e-9,
            abs_tol=1.0e-12,
        ):
            raise ValueError("structured parameter value_si does not match source_value and unit")
        return self


class _RouterModel:
    def __init__(self, router: Router, *, task: str = "planning") -> None:
        self.router = router
        self.task = task

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        return self.router.call(self.task, prompt, max_tokens=max_tokens), 0, 0

    # Capability forwarding. This adapter previously exposed only `complete`, so
    # a provider that could constrain generation to the plan schema looked like
    # one that could not, and the planner fell back to scraping JSON out of
    # prose. That is why a large node graph failed with "no valid JSON object
    # found" / "expected object, got list" and every brief collapsed to one
    # deterministic part. Probed, not assumed, so a provider without the
    # capability still works unchanged.
    @property
    def structured_output_version(self) -> int | None:
        _tier, model = self.router.model_for(self.task)
        version = getattr(model, "structured_output_version", None)
        return 1 if version == 1 else None

    def complete_structured(
        self,
        prompt: str,
        schema: Mapping[str, object],
        max_tokens: int = 32_768,
    ) -> tuple[str, int, int]:
        text = self.router.call(
            self.task,
            prompt,
            max_tokens=max_tokens,
            response_schema=schema,
        )
        return text, 0, 0


class _IncompleteRequirementProposal(ValueError):
    """Model proposal omitted an exactly cited quantitative source clause."""


@dataclass(frozen=True)
class _ProposalAttempt:
    proposal: UniversalPlanProposal | None
    dimension_validation_error: str | None = None
    # The node graph from a model call whose *dimension assignments* were
    # rejected. Previously such an attempt returned `proposal=None` and the
    # graph was discarded, so one bad citation threw away a valid multi-part
    # decomposition and the planner fell back to a single "Custom component".
    # Retained so the narrow dimension classifier can decorate it instead.
    rejected_graph: UniversalPlanProposal | None = None


# Catalogue names whose value the HOST already knows when the request declares an
# overall envelope. Listed rather than pattern-matched so adding an overall-dimension
# measurement is a deliberate act.
_ENVELOPE_MEASUREMENTS: Mapping[str, str] = MappingProxyType(
    {
        "overall_size_x": "overall_x_mm",
        "overall_size_y": "overall_y_mm",
        "overall_size_z": "overall_z_mm",
    }
)


def _declared_envelope_mm(
    normalized_parameters: tuple[tuple[str, object], ...],
) -> dict[str, float]:
    """The overall size the REQUEST stated, keyed by catalogue measurement name.

    Empty when the request declared no envelope -- in which case the model's typing
    stands, because there is nothing authoritative to check it against.
    """

    by_key = dict(normalized_parameters)
    envelope: dict[str, float] = {}
    for measurement, parameter in _ENVELOPE_MEASUREMENTS.items():
        entry = by_key.get(parameter)
        source = getattr(entry, "source_value", None)
        if source is None and isinstance(entry, Mapping):
            source = entry.get("source_value")
        if isinstance(source, (int, float)) and not isinstance(source, bool):
            envelope[measurement] = float(source)
    return envelope

class UniversalPlanner:
    """Create durable universal state, with a deterministic offline path."""

    def __init__(self, *, model: Model | None = None, router: Router | None = None) -> None:
        if model is not None and router is not None:
            raise ValueError("pass model or router, not both")
        self._model = model if model is not None else _RouterModel(router or Router())

    def plan(
        self,
        request: str,
        *,
        use_model: bool = True,
        created_at: str | datetime | None = None,
        normalized_parameters: Mapping[str, NormalizedParameterInput | Mapping[str, object]]
        | None = None,
    ) -> UniversalProjectState:
        request = request.strip()
        if not request:
            raise ValueError("mechanical design request must not be empty")
        proposal, used_model, graph_authored_by_model = (
            self._author_plan(request) if use_model else (None, False, False)
        )
        settled = proposal or _deterministic_proposal(request)
        # Type the requirements HERE, once, and hand the result down as data.
        # Nominating the measurement that will settle a requirement is an act of
        # AUTHORING, not of verifying: it is decidable from the words alone, before
        # any geometry exists. Taking that measurement and comparing it is the
        # verifier's job, later. Keeping the two apart is what lets the design state
        # stay deterministic -- it is rebuilt and compared for identity on resume, so
        # a model call inside it would make every resume fail.
        normalized = _normalize_parameter_inputs(normalized_parameters)
        nominations = (
            self._nominate_measurements(
                settled.requirements, envelope=_declared_envelope_mm(normalized)
            )
            if use_model
            else {}
        )
        return _materialize(
            request,
            settled,
            created_at=_normalize_created_at(created_at),
            normalized_parameters=normalized,
            used_model=used_model,
            graph_authored_by_model=graph_authored_by_model,
            nominations=nominations,
        )

    def _nominate_measurements(
        self,
        requirements: Sequence[str],
        *,
        envelope: dict[str, float] | None = None,
    ) -> dict[str, dict[str, object]]:
        """Ask the model which host measurement would settle each requirement.

        Keyed by the requirement WORDING, because ids are assigned downstream. The
        wording is the exact string the record will carry, so this is an identity
        match on the same value -- not a similarity comparison.

        Fails open to an empty mapping: without nominations the existing gate still
        runs and nothing is credited that was not credited before.
        """

        wordings = [item.strip() for item in requirements if item and item.strip()]
        if not wordings:
            return {}
        try:
            from design_planner.typed_requirements import (
                MEASUREMENTS_BY_NAME,
                extract_for_records,
            )
        except ImportError:
            return {}
        if getattr(self._model, "structured_output_version", None) != 1:
            return {}
        records = [(f"w{index}", text) for index, text in enumerate(wordings)]
        by_key = dict(records)
        try:
            typed = extract_for_records(self._model, records)
        except Exception:  # noqa: BLE001 - nomination must never block planning
            return {}
        nominations: dict[str, dict[str, object]] = {}
        for item in typed.requirements:
            wording = by_key.get(item.requirement_id)
            # An item with neither a measurement nor a declared value used to be dropped
            # here. That verdict -- the model saying nothing in the catalogue settles this
            # and nothing was declared either -- is the only structural evidence that a
            # requirement can never be discharged, and discarding it left the record
            # indistinguishable from a provable one at the point it is stamped mandatory.
            # It is carried now. Doing so cannot disturb content addressing: the record's
            # `acceptance_threshold` is written only when a path is present and `declared`
            # only when non-empty, and such an item has neither.
            if wording is None:
                continue
            nomination: dict[str, object] = {
                "kind": item.kind,
                # `declared` is already validated by TypedRequirement. Carry the
                # structured value even when no catalogue measurement applies; the
                # manufacturing verifier must not recover it from model prose.
                "declared": item.declared,
            }
            # WHAT was declared, when that differs from what was measured. On a record
            # that both measures and declares, `kind` is the measurement's kind and says
            # nothing about the declaration, while both consumers of a declaration require
            # its kind. Emitted ONLY when a declaration is actually present: this mapping
            # becomes the record's `acceptance_threshold`, content addressing is
            # load-bearing, and an always-present key would re-identify every stored
            # artifact. No existing artifact carries a declaration alongside a measurement,
            # so nothing already stored changes shape.
            if item.declared.strip() and item.declared_kind:
                nomination["declared_kind"] = item.declared_kind
            if item.measurement is None:
                nominations[wording] = nomination
                continue
            measurement = MEASUREMENTS_BY_NAME[str(item.measurement)]
            value = item.value
            nomination.update(
                {
                    "comparison": item.comparison,
                    "measurement": str(item.measurement),
                    "path": measurement.path,
                    "unit": measurement.unit,
                    "value": value,
                    "tolerance_mm": item.tolerance(),
                }
            )

            # THE HOST ALREADY KNOWS THE ENVELOPE. When the request states
            # "overall N x M x K mm" the axis-to-value mapping is not a matter of
            # opinion, and the model must not be able to contradict it.
            #
            # Measured, three runs running: a brace allocated 1320 x 20 x 100 was
            # typed `z_size = 20` and built `z = 100`. Its own allocation and its own
            # requirement disagreed about which axis was which, and the part was
            # refused for a contradiction that never had to exist. Same principle as
            # deriving the crank throw from the stroke: two numbers that must agree
            # are two chances to disagree.
            if envelope and str(item.measurement) in _ENVELOPE_MEASUREMENTS:
                value = envelope.get(str(item.measurement), value)
            nomination["value"] = value
            nominations[wording] = nomination
        return nominations

    def _author_plan(
        self,
        request: str,
    ) -> tuple[UniversalPlanProposal | None, bool, bool]:
        """Author the node graph, then resolve dimensions onto it.

        The graph attempt now runs for EVERY brief. It used to be skipped
        whenever the brief contained a quantity -- which is nearly every real
        engineering brief -- and the quantity path built its nodes from
        ``_deterministic_proposal``. So any request that did not match one of the
        two hardcoded engine regexes collapsed to a single "Custom component"
        part, and multi-part decomposition was structurally unreachable rather
        than merely unreliable. The schema always permitted an unbounded node
        array; nothing but this branch prevented using it.

        Ordering matters. Graph authoring is attempted first because it is the
        capability that carries the product. Dimension classification is a
        narrower, more reliable call, so it is used to repair the graph's
        citations rather than to replace the graph.
        """

        graph = self._proposal(request)
        if graph.proposal is not None:
            # One call produced a validated graph and validated citations.
            return graph.proposal, True, True

        has_quantities = _QUANTITY.search(request) is not None
        # Whatever graph the model authored, even if its citations were
        # rejected. Falling back to the deterministic single-part graph is a
        # last resort, not the first response to a citation error.
        base = graph.rejected_graph or _deterministic_proposal(request)

        # `used_model` is True below because a model call really was made, but
        # the GRAPH came from `rejected_graph` or the deterministic/hardcoded
        # path. Conflating the two is what let a measurement score a hardcoded
        # BOM fallback as successful decomposition.
        graph_from_model = graph.rejected_graph is not None
        if has_quantities:
            dimensions = self._dimension_proposal(request)
            if dimensions.proposal is not None:
                return (
                    base.model_copy(
                        update={
                            "dimension_assignments": (
                                dimensions.proposal.dimension_assignments
                            )
                        }
                    ),
                    True,
                    graph_from_model,
                )
            if dimensions.dimension_validation_error is not None:
                return (
                    base.model_copy(
                        update={
                            "dimension_assignments": _unresolved_dimension_assignments(
                                request,
                                dimensions.dimension_validation_error,
                            )
                        }
                    ),
                    True,
                    graph_from_model,
                )

        if graph.dimension_validation_error is not None:
            return (
                base.model_copy(
                    update={
                        "dimension_assignments": _unresolved_dimension_assignments(
                            request,
                            graph.dimension_validation_error,
                        )
                    }
                ),
                True,
                graph_from_model,
            )
        # A model-authored graph with no citation problem still counts as a
        # model result even when there were no quantities to classify.
        if graph.rejected_graph is not None:
            return base, True, True
        return None, False, False

    def _dimension_proposal(self, request: str) -> _ProposalAttempt:
        targets = [
            {
                "quantity_text": match.group(0).strip(),
                "evidence_text": _unique_quantity_evidence(request, match),
            }
            for match in _QUANTITY.finditer(request)
        ]
        schema = DimensionAssignmentProposal.model_json_schema()
        correction = ""
        validation_error: str | None = None
        for _attempt in range(2):
            prompt = build_dimension_classification_prompt(
                request,
                targets,
                schema,
                correction=correction,
            )
            try:
                raw = complete_json(
                    self._model,
                    prompt,
                    schema,
                    max_retries=0,
                )
                classified = DimensionAssignmentProposal.model_validate(raw)
                expected_citations = {
                    (target["quantity_text"], target["evidence_text"]) for target in targets
                }
                actual_citations = {
                    (assignment.quantity_text, assignment.evidence_text)
                    for assignment in classified.dimension_assignments
                }
                if actual_citations != expected_citations:
                    raise ValueError(
                        "dimension assignments must copy every host target citation exactly"
                    )
                assignment_errors = _dimension_assignment_errors(
                    request,
                    classified.dimension_assignments,
                )
                if assignment_errors:
                    raise ValueError("; ".join(assignment_errors))
                proposal = _deterministic_proposal(request).model_copy(
                    update={"dimension_assignments": classified.dimension_assignments}
                )
                return _ProposalAttempt(proposal)
            except (StructuredOutputError, ValidationError, TypeError) as exc:
                correction = str(exc)
            except ValueError as exc:
                validation_error = str(exc)
                correction = validation_error
            except (BudgetExceeded, ZAIHTTPError):
                # An exhausted budget or provider HTTP failure is an
                # infrastructure stop, not a limit of the brief. Swallowing it
                # degrades silently to the deterministic path, which then
                # reports an unclassifiable dimension -- a false engineering
                # verdict that also counts against p.
                raise
            except Exception:
                return _ProposalAttempt(None)
        return _ProposalAttempt(None, validation_error)

    def _proposal(self, request: str) -> _ProposalAttempt:
        correction = ""
        dimension_validation_error: str | None = None
        requirement_validation_error: str | None = None
        rejected_graph: UniversalPlanProposal | None = None
        for _attempt in range(2):
            prompt = build_universal_prompt(
                request + (f"\nRejected-output correction: {correction}" if correction else ""),
                UniversalPlanProposal.model_json_schema(),
            )
            try:
                raw = complete_json(
                    self._model,
                    prompt,
                    UniversalPlanProposal.model_json_schema(),
                    max_retries=0,
                )
                proposal = UniversalPlanProposal.model_validate(raw)
                assignment_errors = _dimension_assignment_errors(
                    request,
                    proposal.dimension_assignments,
                )
                if assignment_errors:
                    dimension_validation_error = "; ".join(assignment_errors)
                    # Keep the graph. Its nodes and interfaces are structurally
                    # valid -- only the dimension citations failed -- and
                    # discarding it here is what made one bad citation collapse
                    # a multi-part decomposition to a single part.
                    rejected_graph = proposal
                    raise ValueError(dimension_validation_error)
                missing_clauses = _unmatched_requirement_quantity_clauses(request, proposal)
                # Retry once with the exact clauses named, then take what the model
                # gives. A dropped clause is a claim that cannot be made, not a part
                # that cannot exist: the unmatched-quantity ledger records it, the
                # publication gate reads that record, coverage becomes incomplete and
                # the clause is refused by name. Raising here instead destroyed the
                # artifact -- measured on a V8 short block, the engine block and the
                # cylinder liner both died with "omitted source quantitative clauses"
                # before any geometry was authored. A part that builds with one claim
                # refused is a success by this project's own standard; a part that
                # does not exist is not.
                if missing_clauses and _attempt == 0:
                    raise _IncompleteRequirementProposal(
                        "model requirement proposal omitted source quantitative clauses: "
                        + "; ".join(f'"{clause}"' for clause in missing_clauses)
                    )
                return _ProposalAttempt(proposal)
            except _IncompleteRequirementProposal as exc:
                requirement_validation_error = str(exc)
                correction = requirement_validation_error
            except (StructuredOutputError, ValidationError, TypeError, ValueError) as exc:
                correction = str(exc)
            except (BudgetExceeded, ZAIHTTPError):
                # Same contract as _dimension_proposal. A 429 or other provider
                # HTTP failure is infrastructure, not a limit of the brief.
                # Swallowing it here silently returns the DETERMINISTIC
                # single-part graph, which is why every brief looked like it
                # could not be decomposed into sub-parts. Measured: a live 429
                # produced "one part: Custom component" for every input.
                raise
            except Exception:
                return _ProposalAttempt(None, None, rejected_graph)
        return _ProposalAttempt(None, dimension_validation_error, rejected_graph)


def _planner_model_id() -> str:
    """Report the model that actually planned, resolved at call time."""

    try:
        _tier, model = Router().model_for("layout_proposal")
    except Exception:
        return "unavailable"
    return str(getattr(model, "model_id", "unknown"))


def _stable(prefix: str, text: str) -> str:
    return f"{prefix}-{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def _normalize_created_at(value: str | datetime | None) -> str:
    if value is None:
        instant = datetime.now(UTC)
    elif isinstance(value, datetime):
        instant = value
    elif isinstance(value, str):
        candidate = value.strip()
        if not candidate:
            raise ValueError("created_at must not be empty")
        try:
            instant = datetime.fromisoformat(
                candidate[:-1] + "+00:00" if candidate.endswith("Z") else candidate
            )
        except ValueError as exc:
            raise ValueError("created_at must be an ISO-8601 timestamp") from exc
    else:
        raise TypeError("created_at must be a string, datetime, or None")
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("created_at must include a timezone")
    normalized = instant.astimezone(UTC)
    timespec = "microseconds" if normalized.microsecond else "seconds"
    return normalized.isoformat(timespec=timespec).replace("+00:00", "Z")


_PARAMETER_SYMBOL = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _normalize_parameter_inputs(
    inputs: Mapping[str, NormalizedParameterInput | Mapping[str, object]] | None,
) -> tuple[tuple[str, NormalizedParameterInput], ...]:
    if inputs is None:
        return ()
    if not isinstance(inputs, Mapping):
        raise TypeError("normalized_parameters must be a mapping")
    if len(inputs) > 64:
        raise ValueError("normalized_parameters may contain at most 64 records")
    normalized: list[tuple[str, NormalizedParameterInput]] = []
    for symbol, raw in inputs.items():
        if not isinstance(symbol, str) or not _PARAMETER_SYMBOL.fullmatch(symbol):
            raise ValueError("structured parameter symbols must be lowercase safe identifiers")
        try:
            record = (
                raw
                if isinstance(raw, NormalizedParameterInput)
                else NormalizedParameterInput.model_validate(raw)
            )
        except (TypeError, ValidationError) as exc:
            raise ValueError(f"invalid structured parameter {symbol!r}: {exc}") from exc
        normalized.append((symbol, record))
    return tuple(sorted(normalized, key=lambda item: item[0]))


# The two hardcoded engine BOMs that used to live here are gone. They matched a
# brief by regex -- one for "four-stroke engine", one for turbojets -- and
# returned a pre-written bill of materials, which capped the product at two
# families AND masked model failures: when graph authoring failed on a
# four-stroke brief the regex silently substituted an 11-part BOM and the run
# looked successful. A 07-29 measurement scored 1/4 for decomposition on exactly
# that basis; the "success" was the hardcoded list, not the model.
#
# They are retained as a coverage floor in tests/retired_engine_boms.py: the
# model must independently produce at least what a regex could. Measured at
# removal, it produces more -- 14 parts against 11, including piston rings,
# wrist pin and rod cap, none of which the hardcoded BOM had.



def _deterministic_proposal(request: str) -> UniversalPlanProposal:
    lowered = request.casefold()
    large = any(word in lowered for word in ("machine", "robot", "vehicle", "system", "two-stage"))
    subject = " ".join(request.split()[:8]).rstrip(".,:;")
    nodes = [ProposedNode(key="project", node_type="project", name=subject)]
    if large:
        nodes.extend(
            [
                ProposedNode(
                    key="system", node_type="system", name="Primary system", parent_key="project"
                ),
                ProposedNode(
                    key="subsystem",
                    node_type="subsystem",
                    name="Mechanical subsystem",
                    parent_key="system",
                ),
                ProposedNode(
                    key="assembly",
                    node_type="assembly",
                    name="Working assembly",
                    parent_key="subsystem",
                ),
            ]
        )
    else:
        nodes.append(
            ProposedNode(
                key="assembly", node_type="assembly", name="Working assembly", parent_key="project"
            )
        )
    nodes.extend(
        [
            ProposedNode(
                key="part", node_type="part", name="Custom component", parent_key="assembly"
            ),
            ProposedNode(
                key="interface",
                node_type="interface",
                name="Primary interface",
                parent_key="assembly",
            ),
        ]
    )
    tasks = [
        ProposedTask(
            key="research",
            task_type="research",
            target_node_keys=["project"],
            method="authoritative source review",
        ),
        ProposedTask(
            key="calculate",
            task_type="calculation",
            target_node_keys=["assembly"],
            dependencies=["research"],
            method="unit-safe calculation",
        ),
        ProposedTask(
            key="geometry",
            task_type="geometry_generation",
            target_node_keys=["part"],
            dependencies=["calculate"],
            method="executable parametric CAD",
        ),
        ProposedTask(
            key="inspect",
            task_type="geometry_inspection",
            target_node_keys=["part"],
            dependencies=["geometry"],
            method="deterministic geometry inspection",
        ),
        ProposedTask(
            key="verify",
            task_type="requirement_verification",
            target_node_keys=["project"],
            dependencies=["inspect"],
            method="criterion-to-evidence evaluation",
        ),
    ]
    return UniversalPlanProposal(
        summary=f"Universal mechanical project for {subject}",
        nodes=nodes,
        requirements=_requirement_clauses(request),
        tasks=tasks,
        next_action="Resolve blocking interface facts, then execute the first ready task.",
    )


_SENTENCE_BOUNDARY = re.compile(r"(?:[;\n]+|(?<!\d)\.(?!\d))")
_QUALIFIER = re.compile(r"\b(with|including|subject\s+to)\b", re.IGNORECASE)
_COORDINATED_CLAUSE = re.compile(
    r"\s+\b(?:and|but)\b\s+"
    r"(?=(?:must|shall|should|needs?\s+to|has\s+to|at\s+least|at\s+most|"
    r"minimum|maximum|approximately|approx\.?|about|~|-?\d))",
    re.IGNORECASE,
)


def _requirement_clauses(request: str) -> list[str]:
    """Preserve bounded source clauses instead of one opaque request record."""

    clauses: list[str] = []
    for sentence in _SENTENCE_BOUNDARY.split(request):
        sentence = " ".join(sentence.split()).strip(" ,")
        if not sentence:
            continue
        qualifier = _QUALIFIER.search(sentence)
        if qualifier is not None:
            head = sentence[: qualifier.start()].strip(" ,")
            tail = sentence[qualifier.end() :].strip(" ,")
            if head:
                clauses.append(head)
            clauses.extend(_split_list_clauses(tail))
            continue
        comma_parts = _split_list_clauses(sentence, split_and=False)
        for part in comma_parts:
            clauses.extend(
                candidate.strip(" ,")
                for candidate in _COORDINATED_CLAUSE.split(part)
                if candidate.strip(" ,")
            )
    if not clauses:
        clauses = [" ".join(request.split())]
    deduplicated: list[str] = []
    seen: set[str] = set()
    for clause in clauses:
        normalized = " ".join(clause.split()).strip(" ,")
        key = normalized.casefold()
        if normalized and key not in seen:
            seen.add(key)
            deduplicated.append(normalized)
        if len(deduplicated) == 32:
            break
    return deduplicated


def _split_list_clauses(value: str, *, split_and: bool = True) -> list[str]:
    parts = re.split(r"\s*,\s*", value)
    output: list[str] = []
    for part in parts:
        candidates = re.split(r"\s+\band\b\s+", part, flags=re.IGNORECASE) if split_and else [part]
        for candidate in candidates:
            candidate = re.sub(
                r"^(?:and|but)\s+",
                "",
                candidate.strip(" ,"),
                flags=re.IGNORECASE,
            )
            if candidate:
                output.append(candidate)
    return output


def _normalized_requirement_wording(wording: str) -> str:
    normalized = " ".join(wording.split()).strip()
    if re.match(
        r"^(?:design|create|develop|plan|build|make|provide|include|ensure|"
        r"support|withstand|use|keep|maintain|must|shall|should)\b",
        normalized,
        flags=re.IGNORECASE,
    ):
        return normalized
    return f"Provide {normalized}"


_QUANTITY_UNIT = r"mm|cm|m|in|inch(?:es)?|ft|N|kN|Pa|kPa|MPa|psi|kg|g|lb|s|min|h|rpm|deg|°"
# A UNIT MAY NOT RUN INTO A LETTER OR A DIGIT.
#
# The letter half has always been here. The digit half was measured missing on
# 2026-08-05: "two M4 clearance holes" matched value "two" with unit "M" -- metres --
# leaving the 4 behind, so the planner raised an unresolved question about a dimensional
# requirement that does not exist. A ten-brief fleet lost its cable clamp to it, twice,
# with the same message, and no geometry was ever authored.
#
# M3 through M10 are ordinary vocabulary in a part brief, not an exotic input. Both
# patterns below share this guard because they share the defect.
_UNIT_MUST_NOT_RUN_INTO = r"[A-Za-z0-9]"
_QUANTITY = re.compile(
    r"(?P<prefix>approximately|approx\.?|about|~|at least|at most|minimum|maximum)?\s*"
    r"(?P<a>-?\d+(?:\.\d+)?)"
    rf"(?:\s*(?P<range_unit>{_QUANTITY_UNIT})?\s*(?:to|–|—|-)\s*"
    r"(?P<b>-?\d+(?:\.\d+)?))?"
    r"(?:\s*(?:±|\+/-)\s*(?P<tol>\d+(?:\.\d+)?))?\s*"
    rf"(?P<unit>{_QUANTITY_UNIT})(?!{_UNIT_MUST_NOT_RUN_INTO})",
    re.IGNORECASE,
)
_WORDED_QUANTITY = re.compile(
    r"\b(?P<value>(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|"
    r"nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
    r"hundred|thousand|point|half|quarter)(?:[-\s]+(?:zero|one|two|three|"
    r"four|five|six|seven|eight|nine|ten|hundred|thousand|point|half|quarter)){0,6})"
    rf"\s*(?P<unit>{_QUANTITY_UNIT})(?!{_UNIT_MUST_NOT_RUN_INTO})",
    re.IGNORECASE,
)


def _quantity_evidence_span(match: re.Match[str]) -> tuple[int, int]:
    raw = match.group(0)
    return match.start() + len(raw) - len(raw.lstrip()), match.end()


def _dimension_assignment_bindings(
    request: str,
    assignments: list[ProposedDimensionAssignment],
) -> tuple[dict[tuple[int, int], ProposedDimensionAssignment], list[str]]:
    matches = list(_QUANTITY.finditer(request))
    expected = {_quantity_evidence_span(match): match.group(0).strip() for match in matches}
    bindings: dict[tuple[int, int], ProposedDimensionAssignment] = {}
    errors: list[str] = []
    for index, assignment in enumerate(assignments, start=1):
        evidence_occurrences = [
            found.start() for found in re.finditer(re.escape(assignment.evidence_text), request)
        ]
        if len(evidence_occurrences) != 1:
            errors.append(
                f"dimension assignment {index} evidence_text must occur exactly once in the request"
            )
            continue
        quantity_occurrences = [
            found.start()
            for found in re.finditer(
                re.escape(assignment.quantity_text),
                assignment.evidence_text,
            )
        ]
        surrounding_evidence = assignment.evidence_text.replace(
            assignment.quantity_text,
            "",
            1,
        )
        if re.search(r"[A-Za-z]", surrounding_evidence) is None:
            errors.append(
                f"dimension assignment {index} evidence must include exact feature context"
            )
            continue
        if len(quantity_occurrences) != 1:
            errors.append(
                f"dimension assignment {index} evidence must contain quantity_text exactly once"
            )
            continue
        start = evidence_occurrences[0] + quantity_occurrences[0]
        span = (start, start + len(assignment.quantity_text))
        if expected.get(span) != assignment.quantity_text:
            errors.append(
                f'dimension assignment {index} quantity_text "{assignment.quantity_text}" '
                "does not exactly cite one host-parsed quantity"
            )
            continue
        if span in bindings:
            errors.append(
                f'dimensional requirement "{assignment.quantity_text}" has multiple assignments'
            )
            continue
        bindings[span] = assignment
    for span, source_text in expected.items():
        if span not in bindings:
            errors.append(f'dimensional requirement "{source_text}" has no model assignment')
    return bindings, errors


def _dimension_assignment_errors(
    request: str,
    assignments: list[ProposedDimensionAssignment],
) -> list[str]:
    return _dimension_assignment_bindings(request, assignments)[1]


def _unmatched_requirement_quantity_clauses(
    request: str,
    proposal: UniversalPlanProposal,
) -> list[str]:
    bindings, errors = _dimension_assignment_bindings(
        request,
        proposal.dimension_assignments,
    )
    if errors:
        raise ValueError("invalid model dimension assignments: " + "; ".join(errors))
    requirement_spans = _exact_source_wording_spans(
        request,
        [(str(index), wording) for index, wording in enumerate(proposal.requirements)],
    )
    missing: list[str] = []
    for match in _QUANTITY.finditer(request):
        span = _quantity_evidence_span(match)
        assignment = bindings[span]
        if assignment.unresolved_reason is not None:
            continue
        if any(
            requirement_start <= span[0] and span[1] <= requirement_end
            for _key, (requirement_start, requirement_end) in requirement_spans
        ):
            continue
        clause = _constraint_source_context(request, match)
        if clause not in missing:
            missing.append(clause)
    return missing


def _unique_quantity_evidence(request: str, match: re.Match[str]) -> str:
    quantity_start, quantity_end = _quantity_evidence_span(match)
    quantity_text = request[quantity_start:quantity_end]
    local_context = _constraint_source_context(request, match)
    if (
        request.count(local_context) == 1
        and local_context.count(quantity_text) == 1
        and len(re.findall(r"[A-Za-z][A-Za-z-]*", local_context)) >= 2
    ):
        return local_context
    for expansion in range(len(request) + 1):
        for left in range(expansion + 1):
            right = expansion - left
            start = max(0, quantity_start - left)
            end = min(len(request), quantity_end + right)
            evidence = request[start:end]
            surrounding = evidence.replace(quantity_text, "", 1)
            if (
                evidence.count(quantity_text) == 1
                and request.count(evidence) == 1
                and len(re.findall(r"[A-Za-z][A-Za-z-]*", surrounding)) >= 2
            ):
                return evidence
    raise ValueError(f'cannot isolate exact evidence for dimensional requirement "{quantity_text}"')


def _unresolved_dimension_assignments(
    request: str,
    validation_error: str,
) -> list[ProposedDimensionAssignment]:
    reason = (
        f"model assignment failed exact-evidence or completeness validation: {validation_error}"
    )[:256]
    return [
        ProposedDimensionAssignment(
            quantity_text=match.group(0).strip(),
            evidence_text=_unique_quantity_evidence(request, match),
            unresolved_reason=reason,
        )
        for match in _QUANTITY.finditer(request)
    ]


def _parameters(
    request: str,
    project_id: str,
    revision_id: str,
    provenance: Provenance,
    normalized_parameters: tuple[tuple[str, NormalizedParameterInput], ...],
) -> list[ParameterRecord]:
    output: list[ParameterRecord] = []
    for index, match in enumerate(_QUANTITY.finditer(request)):
        raw_unit = match.group("unit")
        first_raw_unit = match.group("range_unit") or raw_unit
        unit = {
            "inches": "in",
            "inch": "in",
            "n": "N",
            "kn": "kN",
            "pa": "Pa",
            "kpa": "kPa",
            "mpa": "MPa",
        }.get(first_raw_unit.casefold(), first_raw_unit.casefold())
        terminal_unit = {
            "inches": "in",
            "inch": "in",
            "n": "N",
            "kn": "kN",
            "pa": "Pa",
            "kpa": "kPa",
            "mpa": "MPa",
        }.get(raw_unit.casefold(), raw_unit.casefold())
        value = float(match.group("a"))
        normalized = normalize_quantity(value, unit)
        normalized_unit = _canonical_unit(normalized.dimensions)
        prefix = (match.group("prefix") or "").casefold()
        semantics = {
            "at least": "minimum",
            "minimum": "minimum",
            "at most": "maximum",
            "maximum": "maximum",
        }.get(prefix, "approximate" if prefix else "nominal")
        normalized_range = None
        if match.group("b"):
            semantics = "range"
            other = float(match.group("b"))
            other_normalized = normalize_quantity(other, terminal_unit)
            if normalized.value <= other_normalized.value:
                normalized_range = [normalized.value, other_normalized.value]
        tolerance = None
        if match.group("tol"):
            magnitude = float(match.group("tol"))
            zero = normalize_quantity(0, unit)
            top = normalize_quantity(magnitude, unit)
            tolerance = {
                "style": "bilateral",
                "lower": -(top.value - zero.value),
                "upper": top.value - zero.value,
            }
        output.append(
            ParameterRecord(
                id=_stable("parameter", f"{project_id}:{index}:{match.group(0)}"),
                symbol=f"quantity_{index + 1}",
                name=f"Extracted quantity {index + 1}",
                physical_dimension="+".join(
                    f"{key}^{power}" for key, power in normalized.dimensions.items()
                )
                or "dimensionless",
                original_value_text=match.group(0).strip(),
                original_units=match.group("unit"),
                canonical_value=normalized.value,
                canonical_units=normalized_unit,
                nominal=normalized.value if semantics in {"nominal", "approximate"} else None,
                minimum=normalized.value
                if semantics == "minimum"
                else (normalized_range[0] if normalized_range else None),
                maximum=normalized.value
                if semantics == "maximum"
                else (normalized_range[1] if normalized_range else None),
                approximate=semantics == "approximate",
                tolerance=tolerance,
                source_classification=FactClassification.USER_REQUIREMENT,
                source_reference=revision_id,
                provenance=provenance,
            )
        )
    existing_symbols = {parameter.symbol for parameter in output}
    for symbol, source in normalized_parameters:
        if symbol in existing_symbols:
            raise ValueError(f"structured parameter symbol {symbol!r} is duplicated")
        normalized = normalize_quantity(source.source_value, source.unit)
        output.append(
            ParameterRecord(
                id=_stable("parameter", f"{project_id}:structured:{symbol}"),
                symbol=symbol,
                name=symbol.replace("_", " ").title(),
                physical_dimension="+".join(
                    f"{key}^{power}" for key, power in normalized.dimensions.items()
                )
                or "dimensionless",
                original_value_text=f"{source.source_value:g} {source.unit}",
                original_units=source.unit,
                canonical_value=source.value_si,
                canonical_units=_canonical_unit(normalized.dimensions),
                nominal=source.value_si,
                source_classification=FactClassification.USER_REQUIREMENT,
                source_reference=revision_id,
                provenance=provenance,
            )
        )
    return output


@dataclass(frozen=True)
class _ConstraintObservation:
    parameter_id: str
    key: str
    scope: str
    source_text: str
    source_context: str
    lower: float | None
    upper: float | None
    invalid_range: bool = False
    approximate: bool = False


@dataclass(frozen=True)
class _RequirementQuantityOccurrence:
    parameter_id: str
    source_text: str
    source_context: str
    span: tuple[int, int]
    requirement_ids: tuple[str, ...]
    is_overall_envelope: bool


_CONSTRAINT_KEY_PATTERNS = (
    (
        "overall_x",
        re.compile(
            r"\boverall\s*[-_]?\s*x\b|\bx\s*(?:dimension|size|envelope)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "overall_y",
        re.compile(
            r"\boverall\s*[-_]?\s*y\b|\by\s*(?:dimension|size|envelope)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "overall_z",
        re.compile(
            r"\boverall\s*[-_]?\s*z\b|\bz\s*(?:dimension|size|envelope)\b",
            re.IGNORECASE,
        ),
    ),
    ("width", re.compile(r"\bwidth\b|\bwide\b", re.IGNORECASE)),
    ("depth", re.compile(r"\bdepth\b|\bdeep\b", re.IGNORECASE)),
    (
        "height",
        re.compile(
            r"\bheight\b|\btall\b|\bhigh\b|\bris(?:e|es|ing)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "center_distance",
        re.compile(
            r"\bcent(?:er|re)(?:[-\s]+to[-\s]+cent(?:er|re)|[-\s]+distance)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "stroke_length",
        re.compile(r"(?<!four-)(?<!four )\bstroke\b", re.IGNORECASE),
    ),
    ("lift", re.compile(r"\b(?:valve\s+)?lift\b", re.IGNORECASE)),
    ("module", re.compile(r"\bmodule\b", re.IGNORECASE)),
    ("offset", re.compile(r"\boffset\b", re.IGNORECASE)),
    ("length", re.compile(r"\blength\b|\blong\b", re.IGNORECASE)),
    ("thickness", re.compile(r"\bthickness\b|\bthick\b", re.IGNORECASE)),
    ("diameter", re.compile(r"\bdiameter\b|\bdiametral\b", re.IGNORECASE)),
    ("radius", re.compile(r"\brad(?:ius|ii|ial)\b", re.IGNORECASE)),
)
_QUANTITY_FOLLOWING_KEY_PATTERNS = (
    ("width", re.compile(r"^\s*keyways?\b", re.IGNORECASE)),
    (
        "diameter",
        re.compile(r"^\s*circular\s+(?:inlets?|outlets?)\b", re.IGNORECASE),
    ),
    ("length", re.compile(r"^\s*(?:vertical|horizontal)\s+legs?\b", re.IGNORECASE)),
    (
        "center_distance",
        re.compile(r"^\s*cent(?:er|re)s?\b", re.IGNORECASE),
    ),
    (
        "bolt_circle_diameter",
        re.compile(r"^\s*(?:bolt|pitch)\s+circles?\b", re.IGNORECASE),
    ),
)
_LOCAL_TO_OVERALL = {
    "width": "overall_x",
    "depth": "overall_y",
    "height": "overall_z",
}
_EXPLICIT_OVERALL_CONTEXT = re.compile(
    r"\boverall\b|\benvelope\b|\boutside\s+(?:dimensions?|size)\b",
    re.IGNORECASE,
)
_OVERALL_TRIPLET_CONTEXT = re.compile(
    rf"\b(?:overall|envelope)\b.*?(?P<triplet_x>\d+(?:\.\d+)?)\s*"
    rf"(?:{_QUANTITY_UNIT})?\s*[x×]\s*"
    rf"(?P<triplet_y>\d+(?:\.\d+)?)\s*(?:{_QUANTITY_UNIT})?\s*[x×]\s*"
    rf"(?P<triplet_z>\d+(?:\.\d+)?)\s*(?:{_QUANTITY_UNIT})\b",
    re.IGNORECASE,
)
_ROOT_DIMENSION_CONTEXT = re.compile(
    r"^\s*(?:create|design|develop|build|make|provide)\b",
    re.IGNORECASE,
)
_FEATURE_INSTANCE_QUALIFIER = (
    r"(?:big[-\s]?end(?:\s+crank)?|small[-\s]?end(?:\s+pin)?|"
    r"wrist[-\s]?pin|first|second|third|fourth|left|right|upper|lower|"
    r"front|rear|inlet|outlet)"
)
_CONSTRAINT_SUBJECT = re.compile(
    rf"\b(?:back\s+plates?|"
    rf"(?:{_FEATURE_INSTANCE_QUALIFIER}\s+)?pilot\s+holes?|"
    rf"(?:{_FEATURE_INSTANCE_QUALIFIER}\s+)?through[-\s]?bores?|"
    rf"(?:{_FEATURE_INSTANCE_QUALIFIER}\s+)?bores?|counter[-\s]?bores?|"
    rf"(?:(?:main|rod|left|right)\s+)?journals?|cent(?:er|re)\s+sections?|"
    rf"(?:vertical|horizontal)\s+legs?|circular\s+(?:inlets?|outlets?)|"
    rf"valve\s+lifts?|(?:gear\s+)?modules?|keyways?|(?:bolt|pitch)\s+circles?|"
    rf"enclosures?|brackets?|flanges?|bod(?:y|ies)|boss(?:es)?|bases?|hubs?|fillets?|"
    rf"blades?|walls?|bottoms?|shafts?|tubes?|plates?|gears?|lobes?|counterweights?|"
    rf"(?:{_FEATURE_INSTANCE_QUALIFIER}\s+)?holes?)\b",
    re.IGNORECASE,
)
_SUBJECT_CANONICAL = {
    "back plates": "back_plate",
    "back plate": "back_plate",
    "pilot holes": "pilot_hole",
    "pilot hole": "pilot_hole",
    "through-bores": "bore",
    "through-bore": "bore",
    "through bores": "bore",
    "through bore": "bore",
    "bosses": "boss",
    "boss": "boss",
}
_STRUCTURED_CONSTRAINT_KEYS = {
    "overall_x": "overall_x",
    "overall_y": "overall_y",
    "overall_z": "overall_z",
    "width": "overall_x",
    "depth": "overall_y",
    "height": "overall_z",
    "length": "length",
    "thickness": "thickness",
    "diameter": "diameter",
    "radius": "radius",
}
# Structured symbols are HOST identifiers, and the host spells them with the unit
# attached. Measured 2026-07-30: every generated-CAD part is planned with
# `overall_x_mm`/`overall_y_mm`/`overall_z_mm` (`GeneratedCadExecutor.
# _canonical_state_for_request`), while the table above is keyed on the bare
# axis, so the exact-name lookup missed EVERY production call. The host had
# already derived the part's envelope and the planner then refused the part for
# not knowing what its dimensions meant. The unit tests passed because they pass
# `overall_x`, a symbol no caller sends.
#
# So the symbol is parsed rather than looked up: strip a trailing unit suffix,
# then resolve the role. A suffix is a spelling of the same measurement, not a
# different one.
_SYMBOL_UNIT_SUFFIX = re.compile(rf"_(?:{_QUANTITY_UNIT})$", re.IGNORECASE)


def _structured_constraint_key(symbol: str) -> str | None:
    """The dimensional role a HOST-DECLARED parameter carries, or None.

    Domain-neutral by construction: it reads the host's own measurement
    vocabulary (axes and extents), never the noun of the thing being designed.
    """

    normalized = _SYMBOL_UNIT_SUFFIX.sub("", symbol.strip().casefold())
    return _STRUCTURED_CONSTRAINT_KEYS.get(normalized)


_VAGUE_TERMS = re.compile(
    r"\b(?:compact|lightweight|strong|robust|durable|easy(?:\s+to\s+\w+)?|"
    r"fast|quiet|safe|ergonomic|serviceable|weatherproof|waterproof|"
    r"precise|accurate|efficient|low[-\s]cost|high[-\s]speed)\b",
    re.IGNORECASE,
)


def _bounded_constraint_text(
    request: str,
    match: re.Match[str],
    *,
    boundaries: str,
) -> str:
    start = max(request.rfind(boundary, 0, match.start()) for boundary in boundaries)
    following = [
        position
        for boundary in boundaries
        if (position := request.find(boundary, match.end())) >= 0
    ]
    end = min(following, default=len(request))
    return " ".join(request[start + 1 : end].split()).strip()


def _root_dimension_is_overall(request: str, match: re.Match[str]) -> bool:
    sentence = _bounded_constraint_text(request, match, boundaries=";.\n")
    if _ROOT_DIMENSION_CONTEXT.search(sentence) is None:
        return False
    sentence_start = max(request.rfind(boundary, 0, match.start()) for boundary in ";.\n")
    prefix = request[sentence_start + 1 : match.start()]
    if re.search(r"\b(?:with|including)\b", prefix, re.IGNORECASE) is not None:
        return False
    subjects = {
        _canonical_constraint_subject(subject.group(0))
        for subject in _CONSTRAINT_SUBJECT.finditer(sentence)
    }
    return len(subjects) == 1


def _overall_triplet_axis(request: str, match: re.Match[str]) -> str | None:
    quantity_start, quantity_end = match.span("a")
    for triplet in _OVERALL_TRIPLET_CONTEXT.finditer(request):
        for axis in ("x", "y", "z"):
            axis_start, axis_end = triplet.span(f"triplet_{axis}")
            if axis_start <= quantity_start and quantity_end <= axis_end:
                return axis
    return None


_LOCAL_DIMENSION_GROUP = re.compile(
    rf"(?P<prefix>\d+(?:\.\d+)?\s*(?:{_QUANTITY_UNIT})?\s*[x×]\s*"
    rf"(?:\d+(?:\.\d+)?\s*(?:{_QUANTITY_UNIT})?\s*[x×]\s*)?)"
    rf"(?P<terminal>\d+(?:\.\d+)?)\s*(?P<unit>{_QUANTITY_UNIT})\b",
    re.IGNORECASE,
)
_EXPLICIT_DIMENSION_WORD = (
    r"(?:width|wide|depth|deep|height|tall|high|ris(?:e|es|ing)|length|long|"
    r"thickness|thick|diameter|diametral|rad(?:ius|ii|ial)|module|offset|lift)"
)
_PAIRED_FEATURE_DIMENSIONS = re.compile(
    rf"(?P<first>\d+(?:\.\d+)?\s*(?:{_QUANTITY_UNIT}))\s+"
    rf"(?P<first_role>{_EXPLICIT_DIMENSION_WORD})\s+by\s+"
    rf"(?P<second>\d+(?:\.\d+)?\s*(?:{_QUANTITY_UNIT}))"
    rf"(?:\s+(?P<second_role>{_EXPLICIT_DIMENSION_WORD}))?\s+"
    r"(?P<feature>[A-Za-z][A-Za-z-]*(?:\s+[A-Za-z][A-Za-z-]*){0,5})"
    r"(?=\s*(?:,|;|\.|\band\b|$))",
    re.IGNORECASE,
)
_FEATURE_PHRASE_BOUNDARY = re.compile(
    r"\b(?:above|below|between|through|around|from|into|onto|near|on|of|with|"
    r"rising|rises|extends|equally|spaced|and|or)\b|[,;.\n]",
    re.IGNORECASE,
)


def _local_dimension_group(
    request: str,
    match: re.Match[str],
) -> tuple[re.Match[str], int] | None:
    quantity_start, quantity_end = match.span("a")
    for group in _LOCAL_DIMENSION_GROUP.finditer(request):
        terminal_start, terminal_end = group.span("terminal")
        if terminal_start <= quantity_start and quantity_end <= terminal_end:
            axes = len(re.findall(r"[x×]", group.group(0))) + 1
            return group, axes
    return None


def _paired_feature_dimension(
    request: str,
    match: re.Match[str],
) -> tuple[str, bool] | None:
    quantity_start, quantity_end = _quantity_evidence_span(match)
    for group in _PAIRED_FEATURE_DIMENSIONS.finditer(request):
        first_start, first_end = group.span("first")
        second_start, second_end = group.span("second")
        if first_start <= quantity_start and quantity_end <= first_end:
            return group.group("feature"), False
        if second_start <= quantity_start and quantity_end <= second_end:
            return group.group("feature"), group.group("second_role") is None
    return None


def _canonical_feature_phrase(value: str) -> str | None:
    words = re.findall(r"[A-Za-z][A-Za-z-]*", value.casefold())
    while words and re.fullmatch(_EXPLICIT_DIMENSION_WORD, words[0], re.IGNORECASE):
        words.pop(0)
    while words and re.fullmatch(_EXPLICIT_DIMENSION_WORD, words[-1], re.IGNORECASE):
        words.pop()
    if not words:
        return None
    return "_".join(words[-3:]).removesuffix("s")


def _feature_phrase_has_known_subject(feature: str) -> bool:
    return _CONSTRAINT_SUBJECT.search(feature.replace("_", " ")) is not None


def _following_feature_phrase(request: str, match: re.Match[str]) -> str | None:
    clause_end_candidates = [
        position for boundary in ",;.\n" if (position := request.find(boundary, match.end())) >= 0
    ]
    clause_end = min(clause_end_candidates, default=len(request))
    following = request[match.end() : clause_end].strip()
    boundary = _FEATURE_PHRASE_BOUNDARY.search(following)
    phrase = following[: boundary.start()] if boundary is not None else following
    return _canonical_feature_phrase(phrase)


def _preceding_relational_feature(request: str, match: re.Match[str]) -> str | None:
    clause_start = max(request.rfind(boundary, 0, match.start()) for boundary in ",;.\n")
    prefix = request[clause_start + 1 : match.start()]
    relation = re.search(r"\b(?:ris(?:e|es|ing)|extends?)\s*$", prefix, re.IGNORECASE)
    if relation is None:
        return None
    prior_matches = list(_QUANTITY.finditer(prefix[: relation.start()]))
    phrase_start = prior_matches[-1].end() if prior_matches else 0
    return _canonical_feature_phrase(prefix[phrase_start : relation.start()])


def _constraint_key(request: str, match: re.Match[str]) -> str | None:
    triplet_axis = _overall_triplet_axis(request, match)
    if triplet_axis is not None:
        return f"overall_{triplet_axis}"
    local_group = _local_dimension_group(request, match)
    if local_group is not None:
        return f"extent_axis_{local_group[1]}"
    paired = _paired_feature_dimension(request, match)
    if paired is not None and paired[1]:
        return "paired_extent"

    boundaries = ",;.\n"
    start = max(request.rfind(boundary, 0, match.start()) for boundary in boundaries)
    following = [
        position
        for boundary in boundaries
        if (position := request.find(boundary, match.end())) >= 0
    ]
    end = min(following, default=len(request))
    following_text = request[match.end() : end]
    for key, pattern in _QUANTITY_FOLLOWING_KEY_PATTERNS:
        if pattern.search(following_text) is not None:
            return key

    context_start = max(start + 1, match.start() - 48)
    context_end = min(end, match.end() + 48)
    nearby = request[context_start:context_end]
    quantity_center = match.start() - context_start + len(match.group(0)) / 2
    candidates: list[tuple[int, float, str]] = []
    for key, pattern in _CONSTRAINT_KEY_PATTERNS:
        for term in pattern.finditer(nearby):
            term_center = term.start() + len(term.group(0)) / 2
            lower = math.floor(min(quantity_center, term_center))
            upper = math.ceil(max(quantity_center, term_center))
            crosses_conjunction = (
                re.search(r"\b(?:and|or)\b", nearby[lower:upper], re.IGNORECASE) is not None
            )
            candidates.append(
                (
                    1 if crosses_conjunction else 0,
                    abs(quantity_center - term_center),
                    key,
                )
            )
    if not candidates or min(candidates)[0] == 1:
        nearby_subjects = [
            (
                _canonical_constraint_subject(subject.group(0)),
                subject.start() + len(subject.group(0)) / 2,
            )
            for subject in _CONSTRAINT_SUBJECT.finditer(nearby)
        ]
        hole_subjects = [
            subject for subject in nearby_subjects if _constraint_subject_is_hole(subject[0])
        ]
        if hole_subjects:
            nearest_hole = min(
                hole_subjects,
                key=lambda subject: abs(quantity_center - subject[1]),
            )
            lower = math.floor(min(quantity_center, nearest_hole[1]))
            upper = math.ceil(max(quantity_center, nearest_hole[1]))
            if re.search(r"\b(?:and|or)\b", nearby[lower:upper], re.IGNORECASE) is None:
                return "diameter"
        if nearby_subjects:
            nearest_subject = min(
                nearby_subjects,
                key=lambda subject: abs(quantity_center - subject[1]),
            )[0]
            if nearest_subject == "fillet":
                return "radius"
        return None
    key = min(candidates)[2]
    if key not in _LOCAL_TO_OVERALL:
        return key
    local_context = _bounded_constraint_text(request, match, boundaries=",;.\n")
    if _EXPLICIT_OVERALL_CONTEXT.search(local_context) is not None:
        return _LOCAL_TO_OVERALL[key]
    if _root_dimension_is_overall(request, match):
        return _LOCAL_TO_OVERALL[key]
    return key


def _canonical_constraint_subject(value: str) -> str:
    normalized = " ".join(value.casefold().replace("-", " ").split())
    canonical = _SUBJECT_CANONICAL.get(normalized)
    if canonical is not None:
        return canonical
    return normalized.removesuffix("s").replace(" ", "_")


def _constraint_subject_is_hole(subject: str) -> bool:
    return (
        subject in {"hole", "pilot_hole", "bore", "counterbore"}
        or subject.endswith("_hole")
        or subject.endswith("_bore")
        or subject.endswith("_through_bore")
    )


def _subject_scope_name(
    request: str,
    subject: str,
    subject_start: int,
    *,
    disambiguate: bool = False,
) -> str:
    if not disambiguate:
        return subject
    matching_starts = [
        candidate.start()
        for candidate in _CONSTRAINT_SUBJECT.finditer(request)
        if _canonical_constraint_subject(candidate.group(0)) == subject
    ]
    if len(matching_starts) <= 1:
        return subject
    return f"{subject}_{matching_starts.index(subject_start) + 1}"


def _constraint_scope(request: str, match: re.Match[str], key: str) -> str:
    if key.startswith("overall_"):
        return "overall"
    paired = _paired_feature_dimension(request, match)
    if paired is not None:
        feature = _canonical_feature_phrase(paired[0])
        if feature is not None:
            return f"feature:{feature}"
    relational_feature = _preceding_relational_feature(request, match)
    if relational_feature is not None and not _feature_phrase_has_known_subject(relational_feature):
        return f"feature:{relational_feature}"
    following_feature = _following_feature_phrase(request, match)
    if (
        following_feature is not None
        and not _feature_phrase_has_known_subject(following_feature)
        and (
            key.startswith("extent_axis_")
            or key
            in {
                "width",
                "height",
                "length",
                "thickness",
                "paired_extent",
            }
        )
    ):
        return f"feature:{following_feature}"

    clause_boundaries = ",;.\n"
    clause_start = max(request.rfind(boundary, 0, match.start()) for boundary in clause_boundaries)
    clause_following = [
        position
        for boundary in clause_boundaries
        if (position := request.find(boundary, match.end())) >= 0
    ]
    clause_end = min(clause_following, default=len(request))
    clause = request[clause_start + 1 : clause_end]
    direct_subjects = [
        (
            _canonical_constraint_subject(subject.group(0)),
            subject.start() + len(subject.group(0)) / 2,
            clause_start + 1 + subject.start(),
        )
        for subject in _CONSTRAINT_SUBJECT.finditer(clause)
    ]

    sentence_boundaries = ";.\n"
    sentence_start = max(
        request.rfind(boundary, 0, match.start()) for boundary in sentence_boundaries
    )
    preceding_clause = request[sentence_start + 1 : clause_start + 1]
    inherited_subjects = [
        _canonical_constraint_subject(subject.group(0))
        for subject in _CONSTRAINT_SUBJECT.finditer(preceding_clause)
    ]
    relation_subjects: list[str] = []
    for subject in inherited_subjects:
        if _constraint_subject_is_hole(subject) and subject not in relation_subjects:
            relation_subjects.append(subject)
    for subject, _center, subject_start in direct_subjects:
        if not _constraint_subject_is_hole(subject):
            continue
        scope_name = _subject_scope_name(
            request,
            subject,
            subject_start,
            disambiguate=True,
        )
        if scope_name not in relation_subjects:
            relation_subjects.append(scope_name)
    if key == "center_distance" and len(relation_subjects) >= 2:
        return "relation:" + ".".join(relation_subjects[-2:])

    continuation = re.match(
        r"\s*(?:and\b|each\b|extends?\b|rises?\b)",
        clause,
        re.IGNORECASE,
    )
    quantity_center = match.start() - clause_start - 1 + len(match.group(0)) / 2
    direct_hole_candidates = [
        subject for subject in direct_subjects if _constraint_subject_is_hole(subject[0])
    ]
    key_pattern = next(
        (pattern for candidate_key, pattern in _CONSTRAINT_KEY_PATTERNS if candidate_key == key),
        None,
    )

    def hole_association(subject: tuple[str, float, int]) -> tuple[int, int, float]:
        lower = max(0, math.floor(min(quantity_center, subject[1])))
        upper = min(len(clause), math.ceil(max(quantity_center, subject[1])))
        between = clause[lower:upper]
        has_dimension_term = key_pattern is not None and key_pattern.search(between) is not None
        crosses_conjunction = re.search(r"\b(?:and|or)\b", between, re.IGNORECASE) is not None
        return (
            1 if crosses_conjunction else 0,
            0 if has_dimension_term else 1,
            abs(quantity_center - subject[1]),
        )

    direct_hole = (
        min(direct_hole_candidates, key=hole_association)
        if direct_hole_candidates and key in {"center_distance", "depth", "diameter"}
        else None
    )
    if (
        continuation is not None
        and inherited_subjects
        and not direct_subjects
        and direct_hole is None
    ):
        return f"feature:{inherited_subjects[-1]}"

    if direct_subjects:
        non_hole_subjects = [
            subject for subject in direct_subjects if not _constraint_subject_is_hole(subject[0])
        ]
        keyway = next((subject for subject in non_hole_subjects if subject[0] == "keyway"), None)
        keyway_parents = [subject for subject in non_hole_subjects if subject[0] != "keyway"]
        if keyway is not None and keyway_parents:
            parent = min(
                keyway_parents,
                key=lambda subject: abs(keyway[1] - subject[1]),
            )
            parent_name = _subject_scope_name(request, parent[0], parent[2])
            keyway_name = _subject_scope_name(request, keyway[0], keyway[2])
            return f"feature:{parent_name}.{keyway_name}"
        if direct_hole is not None:
            if non_hole_subjects:
                parent = min(
                    non_hole_subjects,
                    key=lambda subject: abs(direct_hole[1] - subject[1]),
                )
                parent_name = _subject_scope_name(request, parent[0], parent[2])
                same_clause_holes = [
                    subject for subject in direct_hole_candidates if subject[0] == direct_hole[0]
                ]
                hole_name = direct_hole[0]
                if len(same_clause_holes) > 1:
                    hole_index = [subject[2] for subject in same_clause_holes].index(direct_hole[2])
                    hole_name = f"{hole_name}_{hole_index + 1}"
                return f"feature:{parent_name}.{hole_name}"
            hole_name = _subject_scope_name(
                request,
                direct_hole[0],
                direct_hole[2],
                disambiguate=True,
            )
            return f"feature:{hole_name}"
        colon_before_quantity = ":" in clause[: math.floor(quantity_center)]
        trailing_subjects = [subject for subject in direct_subjects if subject[1] > quantity_center]
        candidates = (
            trailing_subjects if colon_before_quantity and trailing_subjects else direct_subjects
        )
        closest = min(
            candidates,
            key=lambda subject: abs(quantity_center - subject[1]),
        )
        scope_name = _subject_scope_name(request, closest[0], closest[2])
        return f"feature:{scope_name}"
    if inherited_subjects:
        return f"feature:{inherited_subjects[-1]}"

    # No subject the host recognises. The fallback scope is normally per-quantity,
    # which means two constraints here can never be compared with each other -- and
    # that is the MIRROR of failing on an unfamiliar noun: an unknown subject makes
    # a real contradiction invisible instead of loud. "at least 120 mm wide and at
    # most 80 mm wide" was correctly refused for an `enclosure` and silently
    # accepted for a `gasket`, on the same sentence.
    #
    # An explicitly bounded quantity is the case where clause structure alone is
    # enough to say the limits describe one thing: a lower and an upper limit on
    # the same dimensional key inside one clause is a range statement. Bare
    # magnitudes keep their per-quantity scope, so "a plate 20 mm wide and a rib
    # 5 mm wide" is still two features rather than one contradiction, and two
    # limits pointing the same way (two minima) still overlap by definition.
    bounded = (match.group("prefix") or "").casefold() in {
        "at least",
        "at most",
        "minimum",
        "maximum",
    }
    source_context = _constraint_source_context(request, match).casefold()
    position = "" if bounded else f"{match.start()}"
    fallback = hashlib.sha256(f"{source_context}:{position}:{key}".encode()).hexdigest()[:16]
    return f"local:{fallback}"


def _constraint_source_context(request: str, match: re.Match[str]) -> str:
    return _bounded_constraint_text(request, match, boundaries=",;.\n")


def _match_interval(match: re.Match[str]) -> tuple[float | None, float | None, bool]:
    terminal_raw_unit = match.group("unit")
    first_raw_unit = match.group("range_unit") or terminal_raw_unit
    unit_aliases = {
        "inches": "in",
        "inch": "in",
        "n": "N",
        "kn": "kN",
        "pa": "Pa",
        "kpa": "kPa",
        "mpa": "MPa",
    }
    first_unit = unit_aliases.get(first_raw_unit.casefold(), first_raw_unit.casefold())
    terminal_unit = unit_aliases.get(terminal_raw_unit.casefold(), terminal_raw_unit.casefold())
    first = normalize_quantity(float(match.group("a")), first_unit).value
    if match.group("b") is not None:
        second = normalize_quantity(float(match.group("b")), terminal_unit).value
        return first, second, first > second
    prefix = (match.group("prefix") or "").casefold()
    if prefix in {"at least", "minimum"}:
        return first, None, False
    if prefix in {"at most", "maximum"}:
        return None, first, False
    tolerance = match.group("tol")
    if tolerance is not None:
        zero = normalize_quantity(0, first_unit).value
        magnitude = normalize_quantity(float(tolerance), first_unit).value - zero
        return first - magnitude, first + magnitude, False
    if prefix in {"approximately", "approx", "approx.", "about", "~"}:
        return None, None, False
    return first, first, False


def _host_declared_roles(
    normalized_parameters: tuple[tuple[str, NormalizedParameterInput], ...],
) -> list[tuple[float, str]]:
    """(SI value, role) for every parameter the HOST itself declared.

    Sorted so the choice below is deterministic across runs -- the design state is
    rebuilt and compared for identity on resume.
    """

    declared = [
        (source.value_si, key)
        for symbol, source in normalized_parameters
        if (key := _structured_constraint_key(symbol)) is not None
    ]
    return sorted(declared, key=lambda entry: (entry[1], entry[0]))


def _host_declared_scope(key: str) -> str:
    """The scope a host-declared role sits in, matching the structured entries."""

    return "overall" if key.startswith("overall_") else f"host:{key}"


def _host_declared_key(
    normalized_parameters: tuple[tuple[str, NormalizedParameterInput], ...],
    lower: float | None,
    upper: float | None,
) -> str | None:
    """The role of a host-declared parameter carrying this exact magnitude.

    THE HOST WROTE THE NUMBER, so nothing is being guessed. A generated part brief
    is composed by the host from an envelope it derived (`part_brief_with_envelope`
    writes "50 mm by 25 mm by 2 mm") and then handed straight back to the planner
    together with that same envelope as structured parameters. Reading the role off
    the host's own declaration is the opposite of inferring it from the words
    around it: it works for a gasket, a shim, a bracket or a turbine disc alike,
    because it never looks at the noun.

    Deliberately same-magnitude, not nearest: an approximate or ranged quantity has
    no single magnitude to match, and a value the host never declared stays
    unclassified rather than being snapped onto the closest thing that fits. The
    comparison is `isclose` at 1e-9 relative rather than `==` only because the two
    sides reach SI by different arithmetic -- 86 mm is 0.08600000000000001 through
    the unit normalizer and 0.086 through the host's own division. That window is
    ~1e-7 mm wide; it cannot absorb a difference any measurement could see.

    Where two declared axes share a magnitude (86 x 86 x 70) the candidates differ
    only in which axis is credited; the numeric constraint they impose is
    identical, so the first in sorted order is taken and no constraint is
    strengthened either way.
    """

    if lower is None or upper is None or lower != upper:
        return None
    return next(
        (
            key
            for value, key in _host_declared_roles(normalized_parameters)
            if math.isclose(value, lower, rel_tol=1e-9, abs_tol=0.0)
        ),
        None,
    )


def _constraint_observations(
    request: str,
    parameters: list[ParameterRecord],
    normalized_parameters: tuple[tuple[str, NormalizedParameterInput], ...],
) -> list[_ConstraintObservation]:
    observations: list[_ConstraintObservation] = []
    matches = list(_QUANTITY.finditer(request))
    for match, parameter in zip(matches, parameters, strict=False):
        key = _constraint_key(request, match)
        lower, upper, invalid_range = _match_interval(match)
        if key is None and not invalid_range:
            key = _host_declared_key(normalized_parameters, lower, upper)
        if key is None:
            continue
        observations.append(
            _ConstraintObservation(
                parameter_id=parameter.id,
                key=key,
                scope=_constraint_scope(request, match, key),
                source_text=match.group(0).strip(),
                source_context=_constraint_source_context(request, match),
                lower=lower,
                upper=upper,
                invalid_range=invalid_range,
                approximate=(match.group("prefix") or "").casefold()
                in {"approximately", "approx", "approx.", "about", "~"},
            )
        )
    structured_by_symbol = dict(normalized_parameters)
    by_symbol = {parameter.symbol: parameter for parameter in parameters}
    for symbol, source in structured_by_symbol.items():
        key = _structured_constraint_key(symbol)
        parameter = by_symbol.get(symbol)
        if key is None or parameter is None:
            continue
        observations.append(
            _ConstraintObservation(
                parameter_id=parameter.id,
                key=key,
                scope="overall" if key.startswith("overall_") else f"structured:{symbol}",
                source_text=f"{source.source_value:g} {source.unit}",
                source_context=f"structured parameter {symbol}",
                lower=source.value_si,
                upper=source.value_si,
            )
        )
    return observations


def _exact_source_wording_spans(
    request: str,
    keyed_wordings: Sequence[tuple[str, str]],
) -> list[tuple[str, tuple[int, int]]]:
    spans: list[tuple[str, tuple[int, int]]] = []
    used_spans: set[tuple[int, int]] = set()
    for key, raw_wording in keyed_wordings:
        wording = raw_wording.strip()
        if not wording:
            continue
        candidates = [
            (found.start(), found.end())
            for found in re.finditer(re.escape(wording), request, re.IGNORECASE)
        ]
        span = next((candidate for candidate in candidates if candidate not in used_spans), None)
        if span is not None:
            used_spans.add(span)
            spans.append((key, span))
    return spans


def _requirement_quantity_occurrences(
    request: str,
    parameters: list[ParameterRecord],
    requirements: list[RequirementRecord],
) -> tuple[_RequirementQuantityOccurrence, ...]:
    """Bind each parsed quantity occurrence to containing requirement wording.

    Matching spans, rather than values or ids, keeps repeated magnitudes separate and
    prevents a local quantity from borrowing coverage from an overall envelope that
    happens to use the same number.
    """

    requirement_spans = _exact_source_wording_spans(
        request,
        [(requirement.id, requirement.original_wording) for requirement in requirements],
    )

    occurrences: list[_RequirementQuantityOccurrence] = []
    for match, parameter in zip(_QUANTITY.finditer(request), parameters, strict=False):
        start, end = _quantity_evidence_span(match)
        containing_requirements = tuple(
            requirement_id
            for requirement_id, (requirement_start, requirement_end) in requirement_spans
            if requirement_start <= start and end <= requirement_end
        )
        key = _constraint_key(request, match)
        occurrences.append(
            _RequirementQuantityOccurrence(
                parameter_id=parameter.id,
                source_text=match.group(0).strip(),
                source_context=_constraint_source_context(request, match),
                span=(start, end),
                requirement_ids=containing_requirements,
                is_overall_envelope=(
                    _overall_triplet_axis(request, match) is not None
                    or (key is not None and key.startswith("overall_"))
                ),
            )
        )
    return tuple(occurrences)


def _model_constraint_observations(
    request: str,
    parameters: list[ParameterRecord],
    assignments: list[ProposedDimensionAssignment],
    normalized_parameters: tuple[tuple[str, NormalizedParameterInput], ...] = (),
) -> tuple[list[_ConstraintObservation], list[tuple[ParameterRecord, ProposedDimensionAssignment]]]:
    bindings, errors = _dimension_assignment_bindings(request, assignments)
    if errors:
        raise ValueError("invalid model dimension assignments: " + "; ".join(errors))
    observations: list[_ConstraintObservation] = []
    unresolved: list[tuple[ParameterRecord, ProposedDimensionAssignment]] = []
    for match, parameter in zip(_QUANTITY.finditer(request), parameters, strict=False):
        assignment = bindings[_quantity_evidence_span(match)]
        lower, upper, invalid_range = _match_interval(match)
        host_key = (
            None if invalid_range else _host_declared_key(normalized_parameters, lower, upper)
        )
        if assignment.unresolved_reason is not None:
            # The model declining is normally decisive -- see the record this
            # feeds. But it cannot be decisive about a number the HOST supplied:
            # a generated part brief is composed from an envelope the host
            # derived and handed back alongside the same brief, so "I cannot tell
            # what this 50 mm is" is answered by the host's own declaration
            # rather than by a guess. Only where the host declared nothing of that
            # magnitude does the model's refusal stand.
            if host_key is None:
                unresolved.append((parameter, assignment))
                continue
        observations.append(
            _ConstraintObservation(
                parameter_id=parameter.id,
                key=assignment.role or host_key or "unresolved",
                scope=(
                    f"feature:{assignment.feature_id}"
                    if assignment.feature_id is not None
                    else _host_declared_scope(host_key or "unresolved")
                ),
                source_text=match.group(0).strip(),
                source_context=assignment.evidence_text,
                lower=lower,
                upper=upper,
                invalid_range=invalid_range,
                approximate=(match.group("prefix") or "").casefold()
                in {"approximately", "approx", "approx.", "about", "~"},
            )
        )
    return observations, unresolved


def _fact_ids_for_text(
    source_text: str,
    requirements: list[RequirementRecord],
    parameter_ids: list[str],
) -> list[str]:
    source = source_text.casefold()
    requirement_ids = [
        requirement.id
        for requirement in requirements
        if source in requirement.original_wording.casefold()
    ]
    return [*parameter_ids, *requirement_ids]


def _planning_issues(
    request: str,
    proposal: UniversalPlanProposal,
    *,
    project_id: str,
    project_node_id: str,
    parameters: list[ParameterRecord],
    normalized_parameters: tuple[tuple[str, NormalizedParameterInput], ...],
    requirements: list[RequirementRecord],
    requirement_quantity_occurrences: tuple[_RequirementQuantityOccurrence, ...],
    provenance: Provenance,
    used_model: bool,
) -> tuple[list[ConflictRecord], list[ConflictRecord]]:
    conflicts: list[ConflictRecord] = []
    questions: list[ConflictRecord] = []
    model_unresolved: list[tuple[ParameterRecord, ProposedDimensionAssignment]] = []
    # What the HOST can derive on its own, computed on both paths and never
    # replaced by the model's reading of the same words. On the model path only its
    # non-envelope structured entries join the conflict checks (unchanged), but the
    # full set is still needed to answer "does the host know how big this is?"
    # below -- an answer that must not depend on whether a model call succeeded.
    host_observations = _constraint_observations(
        request,
        parameters,
        normalized_parameters,
    )
    envelope_determined = {"overall_x", "overall_y", "overall_z"} <= {
        observation.key for observation in host_observations
    }
    if used_model:
        observations, model_unresolved = _model_constraint_observations(
            request,
            parameters,
            proposal.dimension_assignments,
            normalized_parameters,
        )
        observations.extend(
            observation
            for observation in host_observations
            if observation.scope.startswith("structured:")
        )
        for occurrence in requirement_quantity_occurrences:
            if occurrence.requirement_ids or occurrence.is_overall_envelope:
                continue
            questions.append(
                ConflictRecord(
                    id=_stable(
                        "question",
                        (
                            f"{project_id}:unmatched-requirement-quantity:"
                            f"{occurrence.span[0]}:{occurrence.span[1]}"
                        ),
                    ),
                    conflict_type="unmatched_requirement_quantity",
                    summary=(
                        f'Quantitative brief clause "{occurrence.source_context}" has no '
                        "model-authored requirement record."
                    ),
                    blocking=False,
                    blocked_node_ids=[],
                    why_it_matters=(
                        "Without a requirement record, no verification obligation can bind "
                        "this source quantity to measured evidence."
                    ),
                    smallest_useful_question=(
                        f'Which requirement carries "{occurrence.source_text}" from '
                        f'"{occurrence.source_context}"?'
                    ),
                    fact_ids=[occurrence.parameter_id],
                    provenance=provenance,
                )
            )
    else:
        observations = host_observations
        observed_parameter_ids = {observation.parameter_id for observation in observations}
        for match, parameter in zip(
            _QUANTITY.finditer(request),
            parameters,
            strict=False,
        ):
            if (
                parameter.id in observed_parameter_ids
                or _constraint_key(request, match) is not None
            ):
                continue
            source_text = match.group(0).strip()
            source_context = _constraint_source_context(request, match)
            questions.append(
                ConflictRecord(
                    id=_stable(
                        "question",
                        f"{project_id}:unclassified-dimension:{parameter.id}",
                    ),
                    conflict_type="unclassified_dimension_requirement",
                    summary=(f'Dimensional requirement "{source_text}" has no classified role.'),
                    # DECLARED, NOT REFUSED. Reaching here means the host's own
                    # word-level classifier did not recognise the phrasing around a
                    # number -- and that classifier only knows dimension words and a
                    # closed list of feature nouns. Refusing on it made the planner
                    # fail on vocabulary: "50 mm by 25 mm by 2 mm" was rejected for a
                    # bearing shell and a gasket while the identical sentence about a
                    # bore was accepted, and the host had DERIVED that very envelope
                    # itself moments earlier.
                    #
                    # Nothing is credited by letting the part proceed. An
                    # unclassified quantity produces no constraint observation, so it
                    # takes part in no feasibility check and yields no verification
                    # criterion; the requirement clause that carries it stays
                    # mandatory and must still earn measured evidence downstream. The
                    # record below is what keeps that visible. `blocked_node_ids`
                    # stays empty because a record that does not block must not claim
                    # to.
                    blocking=False,
                    why_it_matters=(
                        "The quantity is recorded but carries no feature or parameter role, "
                        "so it constrains nothing and can support no claim that the design "
                        "matches the brief on it."
                    ),
                    smallest_useful_question=(
                        f'Which feature and dimension does "{source_context}" constrain?'
                    ),
                    fact_ids=_fact_ids_for_text(
                        source_text,
                        requirements,
                        [parameter.id],
                    ),
                    provenance=provenance,
                )
            )
    for parameter, assignment in model_unresolved:
        questions.append(
            ConflictRecord(
                id=_stable(
                    "question",
                    f"{project_id}:model-unresolved-dimension:{parameter.id}",
                ),
                conflict_type="unclassified_dimension_requirement",
                summary=(
                    f'Dimensional requirement "{assignment.quantity_text}" is unresolved: '
                    f"{assignment.unresolved_reason}"
                ),
                # STAYS BLOCKING, unlike the host-side case above. The component
                # whose job is to say what a quantity means was asked, had an
                # explicit escape valve, and used it. That is evidence about the
                # BRIEF -- the number really is ambiguous -- not a gap in the host's
                # vocabulary. Fail closed on evidence.
                blocked_node_ids=[project_node_id],
                why_it_matters=(
                    "The cited quantity has no confidently identified feature and role, so "
                    "the planner did not guess."
                ),
                smallest_useful_question=(
                    f'Which feature and dimension does "{assignment.evidence_text}" constrain?'
                ),
                fact_ids=_fact_ids_for_text(
                    assignment.quantity_text,
                    requirements,
                    [parameter.id],
                ),
                provenance=provenance,
            )
        )
    for match in _WORDED_QUANTITY.finditer(request):
        source_text = " ".join(match.group(0).split())
        questions.append(
            ConflictRecord(
                id=_stable(
                    "question",
                    f"{project_id}:unparsed-worded-dimension:{source_text.casefold()}",
                ),
                conflict_type="unclassified_dimension_requirement",
                summary=(f'Dimensional requirement "{source_text}" is not numerically parsed.'),
                blocked_node_ids=[project_node_id],
                why_it_matters=(
                    "A word-form dimension cannot be normalized, carried into geometry, "
                    "or receive verification evidence."
                ),
                smallest_useful_question=(
                    f'What numeric value and feature should replace "{source_text}"?'
                ),
                fact_ids=_fact_ids_for_text(source_text, requirements, []),
                provenance=provenance,
            )
        )

    for observation in observations:
        fact_ids = _fact_ids_for_text(
            observation.source_text,
            requirements,
            [observation.parameter_id],
        )
        if observation.invalid_range:
            conflicts.append(
                ConflictRecord(
                    id=_stable(
                        "conflict",
                        f"{project_id}:inverted-range:{observation.parameter_id}",
                    ),
                    conflict_type="physically_impossible_constraint",
                    summary=(
                        f"{observation.key} range has a lower endpoint greater "
                        "than its upper endpoint."
                    ),
                    blocked_node_ids=[project_node_id],
                    why_it_matters=(
                        "An inverted dimensional range has no feasible value and "
                        "cannot be verified."
                    ),
                    smallest_useful_question=(
                        f"What valid lower and upper limits should define {observation.key}?"
                    ),
                    fact_ids=fact_ids,
                    provenance=provenance,
                )
            )
            continue
        if (
            observation.lower is not None
            and observation.lower <= 0
            or observation.upper is not None
            and observation.upper <= 0
        ):
            conflicts.append(
                ConflictRecord(
                    id=_stable(
                        "conflict",
                        f"{project_id}:non-positive:{observation.parameter_id}",
                    ),
                    conflict_type="physically_impossible_constraint",
                    summary=(f"{observation.key} contains a non-positive physical dimension."),
                    blocked_node_ids=[project_node_id],
                    why_it_matters=(
                        "A physical size must be positive before geometry can be "
                        "generated or verified."
                    ),
                    smallest_useful_question=(
                        f"What positive value or range should define {observation.key}?"
                    ),
                    fact_ids=fact_ids,
                    provenance=provenance,
                )
            )

    observations_by_scope_and_key: dict[tuple[str, str], list[_ConstraintObservation]] = {}
    for observation in observations:
        if not observation.invalid_range and not observation.approximate:
            observations_by_scope_and_key.setdefault(
                (observation.scope, observation.key), []
            ).append(observation)
    for (_scope, key), grouped in sorted(observations_by_scope_and_key.items()):
        finite_lowers = [
            observation.lower for observation in grouped if observation.lower is not None
        ]
        finite_uppers = [
            observation.upper for observation in grouped if observation.upper is not None
        ]
        if not finite_lowers or not finite_uppers:
            continue
        highest_lower = max(finite_lowers)
        lowest_upper = min(finite_uppers)
        # "No overlapping feasible value" must mean a real disagreement, not a
        # binary-representation one. Two routes to the same SI magnitude do not
        # agree bit for bit -- 86 mm is 0.08600000000000001 through the unit
        # normalizer and 0.086 through a caller's own division -- and a bare `<=`
        # reports that 1e-17 gap as a physically impossible constraint. The tolerance
        # is ~1e-7 mm wide; nothing a measurement could distinguish fits inside it.
        if highest_lower <= lowest_upper or math.isclose(
            highest_lower,
            lowest_upper,
            rel_tol=1e-9,
            abs_tol=0.0,
        ):
            continue
        parameter_ids = [observation.parameter_id for observation in grouped]
        source_text = " / ".join(observation.source_text for observation in grouped)
        grouped_fact_ids = list(parameter_ids)
        for observation in grouped:
            for fact_id in _fact_ids_for_text(
                observation.source_text,
                requirements,
                [],
            ):
                if fact_id not in grouped_fact_ids:
                    grouped_fact_ids.append(fact_id)
        conflicts.append(
            ConflictRecord(
                id=_stable(
                    "conflict",
                    f"{project_id}:incompatible-envelope:{_scope}:{key}:{':'.join(parameter_ids)}",
                ),
                conflict_type="conflicting_envelope_constraints",
                summary=f"{key} constraints have no overlapping feasible value.",
                blocked_node_ids=[project_node_id],
                why_it_matters=("Geometry cannot satisfy mutually exclusive envelope limits."),
                smallest_useful_question=(f"Which constraint should govern {key}: {source_text}?"),
                fact_ids=grouped_fact_ids,
                provenance=provenance,
            )
        )

    quantity_spans = [(match.start(), match.end()) for match in _QUANTITY.finditer(request)]
    seen_terms: set[str] = set()
    for match in _VAGUE_TERMS.finditer(request):
        term = " ".join(match.group(0).split())
        term_key = term.casefold()
        if term_key in seen_terms:
            continue
        if term_key == "high" and any(
            start <= match.start() <= end + 12 for start, end in quantity_spans
        ):
            continue
        seen_terms.add(term_key)
        questions.append(
            ConflictRecord(
                id=_stable("question", f"{project_id}:unquantified:{term_key}"),
                conflict_type="unquantified_requirement",
                summary=f'The term "{term}" has no measurable acceptance threshold.',
                blocked_node_ids=[project_node_id],
                why_it_matters=(
                    "The requirement cannot receive objective passing evidence "
                    "until its threshold is defined."
                ),
                smallest_useful_question=(f'What measurable threshold defines "{term}"?'),
                fact_ids=_fact_ids_for_text(term, requirements, []),
                provenance=provenance,
            )
        )

    for observation in observations:
        if not observation.approximate:
            continue
        questions.append(
            ConflictRecord(
                id=_stable(
                    "question",
                    f"{project_id}:approximate:{observation.parameter_id}",
                ),
                conflict_type="unquantified_tolerance",
                summary=(
                    f"The approximate {observation.key} value "
                    f'"{observation.source_text}" has no tolerance.'
                ),
                blocked_node_ids=[project_node_id],
                why_it_matters=(
                    "Approximation without a permitted variation cannot be evaluated consistently."
                ),
                smallest_useful_question=(f"What tolerance is acceptable for {observation.key}?"),
                fact_ids=_fact_ids_for_text(
                    observation.source_text,
                    requirements,
                    [observation.parameter_id],
                ),
                provenance=provenance,
            )
        )

    # A model question is a PROPOSAL, and proposals are not evidence anywhere else
    # in this system. Promoting every one of them straight to a refusal gave the
    # model an unchecked veto over the host: a part whose envelope the host had
    # already derived died on "The planner identified a required user decision"
    # -- a summary that does not even say what the decision was, because the host
    # never had a way to tell a real gap from a stylistic "which alloy?".
    #
    # So the host decides, from what it can itself derive, whether it is able to
    # proceed: it can when the overall envelope is determined on all three axes,
    # which is exactly the input geometry authoring needs. With that in hand the
    # question is recorded and the work continues, and the rest of the pipeline
    # keeps anything the question left open from being credited -- an unanswered
    # question yields no measurement, and no measurement yields no passing
    # evidence. Without a determined envelope there is nothing to author and the
    # question genuinely blocks.
    #
    # Contradictions the model may have been asking about are not covered by this:
    # the host's own conflict checks above find those, and they stay blocking.
    for index, question in enumerate(proposal.blocking_questions):
        wording = " ".join(question.split()).strip()
        if not wording:
            continue
        questions.append(
            ConflictRecord(
                id=_stable(
                    "question",
                    f"{project_id}:proposal:{index}:{wording}",
                ),
                conflict_type="planner_question",
                summary="The planner identified a required user decision.",
                blocking=not envelope_determined,
                blocked_node_ids=[] if envelope_determined else [project_node_id],
                why_it_matters=(
                    "The design state must preserve this open question rather "
                    "than assume an answer."
                ),
                smallest_useful_question=wording,
                provenance=provenance,
            )
        )
    return conflicts, questions


def _canonical_unit(dimensions: dict[str, int]) -> str:
    known = {
        (("length", 1),): "m",
        (("mass", 1),): "kg",
        (("time", 1),): "s",
        (("angle", 1),): "rad",
        (("time", -1),): "Hz",
        (("length", 1), ("mass", 1), ("time", -2)): "N",
        (("length", -1), ("mass", 1), ("time", -2)): "Pa",
    }
    return known.get(tuple(sorted(dimensions.items())), "SI")


def _requirement_allocation_targets(
    wording: str,
    proposal: UniversalPlanProposal,
    node_ids: Mapping[str, str],
) -> list[str]:
    normalized = " ".join(wording.casefold().split())
    component_targets = [
        node_ids[node.key]
        for node in proposal.nodes
        if node.node_type == "part"
        and any(
            re.search(
                rf"(?<![a-z0-9-]){re.escape(' '.join(term.casefold().split()))}(?![a-z0-9-])",
                normalized,
            )
            is not None
            for term in node.requirement_terms
            if term.strip()
        )
    ]
    return component_targets or [node_ids["project"]]


def _nomination_measures_something(nomination: Mapping[str, object]) -> bool:
    """The model nominated a catalogue measurement that settles this requirement."""

    path = nomination.get("path")
    return isinstance(path, str) and bool(path)


def _nomination_declares_something(nomination: Mapping[str, object]) -> bool:
    """The model supplied a declared value -- a material, a process, a treatment."""

    declared = nomination.get("declared")
    return isinstance(declared, str) and bool(declared.strip())


def _nothing_can_settle(nomination: Mapping[str, object]) -> bool:
    """True only when the model POSITIVELY typed this as settleable by nothing.

    An ABSENT nomination must never reach this conclusion. `_nominate_measurements`
    returns an empty mapping on any exception, deliberately, so that nomination can
    never block planning. Inferring unsettleability from a missing entry would turn one
    provider outage into a silent, run-wide demotion of every requirement, which is a
    far worse failure than the one this exists to fix -- the publication gate would
    stop holding anything and nothing would look wrong.

    So absence returns False and the requirement keeps its obligation.
    """

    if not nomination:
        return False
    return not _nomination_measures_something(nomination) and not _nomination_declares_something(
        nomination
    )


def _materialize(
    request: str,
    proposal: UniversalPlanProposal,
    *,
    created_at: str,
    normalized_parameters: tuple[tuple[str, NormalizedParameterInput], ...],
    used_model: bool,
    graph_authored_by_model: bool = False,
    nominations: Mapping[str, Mapping[str, object]] | None = None,
) -> UniversalProjectState:
    provisional = _materialize_revision(
        request,
        proposal,
        created_at=created_at,
        normalized_parameters=normalized_parameters,
        used_model=used_model,
        graph_authored_by_model=graph_authored_by_model,
        revision_id="revision-materialization-pending",
        nominations=nominations,
    )
    return _materialize_revision(
        request,
        proposal,
        created_at=created_at,
        normalized_parameters=normalized_parameters,
        used_model=used_model,
        graph_authored_by_model=graph_authored_by_model,
        revision_id=f"revision-{provisional.state_hash}",
        nominations=nominations,
    )


def _materialize_revision(
    request: str,
    proposal: UniversalPlanProposal,
    *,
    created_at: str,
    normalized_parameters: tuple[tuple[str, NormalizedParameterInput], ...],
    used_model: bool,
    graph_authored_by_model: bool,
    revision_id: str,
    nominations: Mapping[str, Mapping[str, object]] | None = None,
) -> UniversalProjectState:
    request_hash = content_sha256(request)
    project_id = _stable("project", request)
    provenance = Provenance(
        classification=(
            FactClassification.MODEL_PROPOSAL if used_model else FactClassification.DERIVED_VALUE
        ),
        actor=(
            "lattice-universal-planner" if used_model else "lattice-universal-planner:deterministic"
        ),
        created_at=created_at,
        model_provider=(resolved_text_provider() if used_model else None),
        # Read from the router, never hardcoded. A recorded model_id of
        # "glm-5.2" on a run planned by another provider is a provenance lie:
        # it makes a reproducibility claim about a model that never ran.
        model_id=(_planner_model_id() if used_model else None),
        prompt_id=UNIVERSAL_PLANNER_PROMPT_ID if used_model else None,
        prompt_version=UNIVERSAL_PLANNER_PROMPT_VERSION if used_model else None,
        input_hashes=[request_hash],
        rationale_summary=(
            "Schema-validated model-authored hierarchical decomposition."
            if graph_authored_by_model
            else "Model-classified dimensions over a deterministic graph."
            if used_model
            else "Deterministic noun-agnostic offline decomposition."
        ),
    )
    user_provenance = Provenance(
        classification=FactClassification.USER_REQUIREMENT,
        actor="user",
        created_at=created_at,
        input_hashes=[request_hash],
        rationale_summary="Quantity or requirement supplied by the user.",
    )
    issue_provenance = Provenance(
        classification=FactClassification.DERIVED_VALUE,
        actor="lattice-universal-planner:deterministic-checks",
        created_at=created_at,
        input_hashes=[request_hash],
        rationale_summary=(
            "Deterministic ambiguity and numeric-feasibility checks; no resolution was inferred."
        ),
    )
    node_ids = {node.key: _stable("node", f"{project_id}:{node.key}") for node in proposal.nodes}
    parameters = _parameters(
        request,
        project_id,
        revision_id,
        user_provenance,
        normalized_parameters,
    )
    parameter_ids = [parameter.id for parameter in parameters]

    def typed_nomination(wording: str) -> Mapping[str, object]:
        nomination = (nominations or {}).get(wording.strip())
        return nomination if isinstance(nomination, Mapping) else {}

    requirements = [
        RequirementRecord(
            id=_stable("requirement", f"{project_id}:{index}:{wording}"),
            original_wording=wording,
            normalized_wording=_normalized_requirement_wording(wording),
            requirement_type="user_intent",
            # AN OBLIGATION NOBODY CAN DISCHARGE IS NOT AN OBLIGATION.
            #
            # `generated_cad.py:6139` settled the same rule for a neighbouring case:
            # "AN INVENTED FACT MUST NOT BECOME AN OBLIGATION ... an unspecified material
            # is omitted from the brief rather than invented, so no obligation is
            # manufactured about a fact the system made up."
            #
            # Measured 2026-08-05 on an unseen brief: "a hex key holder ... 90 x 25 x 12
            # mm, machined from 6061-T6 aluminium" produced a third mandatory requirement,
            # "Clearance fit between holder through holes and inserted hex keys", whose
            # wording appears nowhere in the brief. The model had typed it `behaviour`
            # with no measurement and no declaration -- it can never be proven or
            # disproven from geometry -- and that verdict was dropped one function earlier.
            # The part built correctly, passed vision on the first iteration, and refused.
            #
            # The judgement is the MODEL'S, from a closed eleven-value kind vocabulary and
            # a published measurement catalogue; the host reads the structure, never the
            # prose. Demotion is not absolution: the requirement is still recorded and
            # still reported as unproven. It simply stops blocking the claims that WERE
            # proven, which is the difference between refusing a claim and refusing a part.
            mandatory=not _nothing_can_settle(typed_nomination(wording)),
            source_classification=FactClassification.USER_REQUIREMENT,
            # Filled from source occurrences after records have stable IDs. Value-only
            # substring matching collapsed two distinct facts whenever they shared a number.
            quantity_references=[],
            allocation_targets=_requirement_allocation_targets(wording, proposal, node_ids),
            provenance=user_provenance,
            # The measurement the model nominated to settle this requirement, if it
            # nominated one. Carried on the record so every downstream reader sees the
            # SAME nomination without re-asking a model -- which is what keeps the
            # design state reproducible across a resume.
            verification_method=(
                "typed requirement measurement"
                if _nomination_measures_something(typed_nomination(wording))
                else None
            ),
            acceptance_threshold=(
                dict(typed_nomination(wording))
                if _nomination_measures_something(typed_nomination(wording))
                else None
            ),
            declared=(
                typed_nomination(wording).get("declared")
                if _nomination_declares_something(typed_nomination(wording))
                else None
            ),
            # The declaration's OWN kind when the nomination carried one, falling back to
            # `kind` for the records where they are the same thing -- a material-only
            # requirement types as `material` and declares a material.
            declared_kind=(
                (
                    typed_nomination(wording).get("declared_kind")
                    or typed_nomination(wording).get("kind")
                )
                if _nomination_declares_something(typed_nomination(wording))
                and isinstance(
                    typed_nomination(wording).get("declared_kind")
                    or typed_nomination(wording).get("kind"),
                    str,
                )
                else None
            ),
        )
        for index, wording in enumerate(proposal.requirements)
    ]
    requirement_quantity_occurrences = _requirement_quantity_occurrences(
        request,
        parameters,
        requirements,
    )
    quantity_references_by_requirement: dict[str, list[str]] = {}
    for occurrence in requirement_quantity_occurrences:
        for requirement_id in occurrence.requirement_ids:
            quantity_references_by_requirement.setdefault(requirement_id, []).append(
                occurrence.parameter_id
            )
    requirements = [
        requirement.model_copy(
            update={
                "quantity_references": quantity_references_by_requirement.get(
                    requirement.id,
                    [],
                )
            }
        )
        for requirement in requirements
    ]
    conflicts, unresolved_questions = _planning_issues(
        request,
        proposal,
        project_id=project_id,
        project_node_id=node_ids["project"],
        parameters=parameters,
        normalized_parameters=normalized_parameters,
        requirements=requirements,
        requirement_quantity_occurrences=requirement_quantity_occurrences,
        provenance=issue_provenance,
        used_model=used_model,
    )
    issues = [*conflicts, *unresolved_questions]
    requirements = [
        requirement.model_copy(
            update={
                "conflict_ids": [issue.id for issue in issues if requirement.id in issue.fact_ids]
            }
        )
        for requirement in requirements
    ]
    parameter_node_ids = {
        parameter.id: _stable("node", f"{project_id}:parameter:{parameter.id}")
        for parameter in parameters
    }
    requirement_node_ids = {
        requirement.id: _stable("node", f"{project_id}:requirement:{requirement.id}")
        for requirement in requirements
    }
    nodes = [
        DesignNode(
            id=node_ids[node.key],
            node_type=node.node_type,
            name=node.name,
            revision_id=revision_id,
            state=(WorkState.BLOCKED if node.endpoint_keys else WorkState.PENDING),
            record_references=parameter_ids if node.key == "part" else [],
            attributes=(
                {
                    "relationship_type": node.relationship_type,
                    "endpoint_node_ids": [node_ids[key] for key in node.endpoint_keys],
                    "verification_status": "not_verifiable",
                    "geometry_defined": False,
                    "dimensions": None,
                }
                if node.endpoint_keys
                # Carried only when the part actually repeats. An always-present key
                # would re-identify every stored artifact, which has happened here
                # before, so a quantity of one stays silent and hashes unchanged.
                else {"quantity": node.quantity}
                if node.quantity > 1
                else {}
            ),
            provenance=provenance,
        )
        for node in proposal.nodes
    ]
    nodes.extend(
        DesignNode(
            id=parameter_node_ids[parameter.id],
            node_type="parameter",
            name=parameter.name,
            description=parameter.description,
            revision_id=revision_id,
            record_references=[parameter.id],
            provenance=parameter.provenance,
        )
        for parameter in parameters
    )
    nodes.extend(
        DesignNode(
            id=requirement_node_ids[requirement.id],
            node_type="requirement",
            name=requirement.normalized_wording,
            revision_id=revision_id,
            record_references=[requirement.id],
            provenance=requirement.provenance,
        )
        for requirement in requirements
    )
    edges = [
        DesignEdge(
            id=_stable("edge", f"{node.parent_key}:{node.key}"),
            edge_type="contains",
            source_node_id=node_ids[node.parent_key],
            target_node_id=node_ids[node.key],
            revision_id=revision_id,
            propagates_change=True,
            provenance=provenance,
        )
        for node in proposal.nodes
        if node.parent_key
    ]
    edges.extend(
        DesignEdge(
            id=_stable("edge", f"interface-endpoint:{node.key}:{index}:{endpoint}"),
            edge_type="interface_endpoint",
            source_node_id=node_ids[endpoint],
            target_node_id=node_ids[node.key],
            revision_id=revision_id,
            propagates_change=True,
            attributes={
                "endpoint_role": "a" if index == 0 else "b",
                "relationship_type": node.relationship_type,
                "verification_status": "not_verifiable",
            },
            provenance=provenance,
        )
        for node in proposal.nodes
        if node.endpoint_keys
        for index, endpoint in enumerate(node.endpoint_keys)
    )
    parameter_target = node_ids.get("part", node_ids["project"])
    edges.extend(
        DesignEdge(
            id=_stable("edge", f"parameter:{parameter.id}:{parameter_target}"),
            edge_type="controls",
            source_node_id=parameter_node_ids[parameter.id],
            target_node_id=parameter_target,
            revision_id=revision_id,
            propagates_change=True,
            provenance=parameter.provenance,
        )
        for parameter in parameters
    )
    edges.extend(
        DesignEdge(
            id=_stable("edge", f"requirement:{requirement.id}:{target}"),
            edge_type="implements",
            source_node_id=requirement_node_ids[requirement.id],
            target_node_id=target,
            revision_id=revision_id,
            propagates_change=True,
            provenance=requirement.provenance,
        )
        for requirement in requirements
        for target in requirement.allocation_targets
    )
    tasks: list[EngineeringTaskRecord | GeometryTaskRecord] = []
    task_node_ids = {
        task.key: _stable("node", f"{project_id}:task:{task.key}") for task in proposal.tasks
    }
    task_record_ids = {
        task.key: _stable("task", f"{project_id}:{task.key}") for task in proposal.tasks
    }
    for task in proposal.tasks:
        nodes.append(
            DesignNode(
                id=task_node_ids[task.key],
                node_type="task",
                name=task.task_type,
                revision_id=revision_id,
                dependency_ids=[task_node_ids[key] for key in task.dependencies],
                record_references=[task_record_ids[task.key]],
                provenance=provenance,
            )
        )
        for target in task.target_node_keys:
            edges.append(
                DesignEdge(
                    id=_stable("edge", f"{target}:{task.key}"),
                    edge_type="requires",
                    source_node_id=node_ids[target],
                    target_node_id=task_node_ids[task.key],
                    revision_id=revision_id,
                    propagates_change=True,
                    provenance=provenance,
                )
            )
        record = (
            GeometryTaskRecord if task.task_type == "geometry_generation" else EngineeringTaskRecord
        )
        tasks.append(
            record(
                id=task_record_ids[task.key],
                task_type=task.task_type,
                stage=task.task_type,
                graph_revision_id=revision_id,
                input_node_ids=[node_ids[key] for key in task.target_node_keys],
                target_node_ids=[node_ids[key] for key in task.target_node_keys],
                method=task.method,
                expected_outputs=[task.task_type],
                status=WorkState.PENDING,
                provenance=provenance,
            )
        )
    verification_task_keys = [
        task.key for task in proposal.tasks if task.task_type == "requirement_verification"
    ]
    if verification_task_keys:
        verification_node_id = task_node_ids[verification_task_keys[0]]
        edges.extend(
            DesignEdge(
                id=_stable(
                    "edge",
                    f"verification:{requirement.id}:{verification_node_id}",
                ),
                edge_type="verified_by",
                source_node_id=requirement_node_ids[requirement.id],
                target_node_id=verification_node_id,
                revision_id=revision_id,
                propagates_change=True,
                provenance=requirement.provenance,
            )
            for requirement in requirements
        )
    graph = DesignGraph(
        graph_id=_stable("graph", project_id),
        project_id=project_id,
        revision_id=revision_id,
        nodes=nodes,
        edges=edges,
    )
    verify_task = next(task.id for task in tasks if task.task_type == "requirement_verification")
    criteria = [
        VerificationCriterionRecord(
            id=_stable("criterion", req.id),
            requirement_id=req.id,
            allocated_node_ids=req.allocation_targets,
            verification_task_id=verify_task,
            method="evidence review",
            pass_fail_criteria={"rule": "explicit passing evidence required"},
            invalidating_node_ids=req.allocation_targets,
        )
        for req in requirements
    ]
    spec = UniversalDesignSpec(
        project_id=project_id,
        design_id=_stable("design", project_id),
        revision_id=revision_id,
        created_at=created_at,
        updated_at=created_at,
        creating_actor=provenance.actor,
        model_provider=provenance.model_provider,
        model_id=provenance.model_id,
        planner_prompt_id=UNIVERSAL_PLANNER_PROMPT_ID,
        planner_prompt_version=UNIVERSAL_PLANNER_PROMPT_VERSION,
        planner_prompt_hash=UNIVERSAL_PLANNER_PROMPT_HASH,
        tool_contract_version=UNIVERSAL_PLANNER_TOOL_CONTRACT_VERSION,
        input_hashes=[request_hash],
        graph_hash=graph.canonical_hash(),
        original_user_request=request,
        normalized_engineering_intent=proposal.summary,
        requested_deliverables=[
            "executable geometry",
            "inspection evidence",
            "verification matrix",
        ],
        requirements=requirements,
        conflicts=conflicts,
        unresolved_questions=unresolved_questions,
        parameters=parameters,
        tasks=tasks,
        verification_criteria=criteria,
    )
    engineering_program = build_engineering_program(
        spec,
        graph,
        created_at=created_at,
    )
    return UniversalProjectState.seal(
        id=_stable("ups", project_id),
        spec=spec,
        graph=graph,
        engineering_program=engineering_program,
    )
