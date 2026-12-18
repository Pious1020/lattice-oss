"""Contained model-authored CAD for the standard universal-code fallback.

The deterministic BuildPlan kernel remains the fast path. When its fixed
feature vocabulary cannot faithfully express a request, the same user brief is
promoted here without a prefix or feature flag. Model-authored source remains
admitted by the existing fail-closed source policy, executes only with the
``generated_cad`` containment profile, and publishes opaque, hash-bound
artifacts for an independent verification pass.
"""

from __future__ import annotations

import ast
import functools
import hashlib
import hmac
import inspect
import json
import logging
import math
import os
import platform
import re
import secrets
import stat
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata as importlib_metadata
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any, get_args

try:
    import fcntl
except ImportError:  # pragma: no cover - generated-CAD containment is POSIX-only
    fcntl = None  # type: ignore[assignment]

from cad_runner import run_generated_part_source
from cad_runner.runner import (
    MAX_GENERATED_TIMEOUT_S,
    verify_generated_step_artifact_with_declared_structure,
)
from cad_runner.containment import detect_capabilities
from cad_runner.source_policy import SourcePolicyError, validate_source
from design_planner import UniversalPlanner
from design_state import (
    FactClassification,
    MaterialProcessRecord,
    Provenance,
    RequirementRecord,
    UniversalProjectState,
    VerificationCriterionRecord,
    content_sha256 as design_content_sha256,
    normalize_quantity,
)
from engineering_workspaces.authoring_protocol import (
    ABSENT_CONTENT_HASH,
    AuthoringProtocolError,
    PatchBundle,
    PatchIntent,
    PromptKind,
    PromptRegistry,
    content_hash,
    file_map_hash,
)
from engineering_workspaces.artifacts import ArtifactBatchItem, ArtifactError, ArtifactRef
from engineering_workspaces.generated_workspace import (
    CheckpointRecord,
    EvidenceRecord as WorkspaceEvidenceRecord,
    EvidenceStatus as WorkspaceEvidenceStatus,
    GeneratedEngineeringWorkspace,
    SourceCandidateMetadata,
    ValidationOutcome,
    WorkspaceError,
    canonical_json_bytes,
)
from engineering_workspaces.publication import (
    CheckStatus,
    EvidenceProducerKind,
    EvidenceRecord as PublicationEvidenceRecord,
    EvidenceResult,
    PublicationCandidate,
    PublicationGate,
    PublicationStatus,
    RequirementEvidenceRule,
)
from engineering_workspaces.repair import (
    CapabilityLimitResult,
    DiagnosticClass,
    RepairBudget,
    RepairPromptKind,
    RepairStateMachine,
    route_diagnostic,
)
from engineering_workspaces.tool_plugins import (
    TOOL_PLUGIN_SDK_VERSION,
    ToolPluginError,
    ToolPluginEvidenceAuthority,
    ToolPluginEvidenceWriter,
    ToolPluginManifest,
    ToolPluginRegistry,
    ToolPluginState,
)
from .calculation_services import (
    AnalysisRequirementDispatch,
    CalculationInput,
    default_calculation_registry,
)
from .manufacturing import (
    evaluate_declared_manufacturing_evidence,
    infer_manufacturing_process,
)
from design_state.manufacturing import (
    DECLARED_FROM_BRIEF_METHOD,
    DECLARED_MATERIAL_PROCESS_SCOPE,
)

from generation_loop import (
    CancellationToken,
    ConstructionWitnessDeclarationError,
    DimensionalAssertion,
    EngineeringExecutionGraph,
    EngineeringNodeStatus,
    ExecutionCancelled,
    GenerationLoop,
    PartBrief,
    PartResult,
    Verdict,
    construction_source_without_witnesses,
    extract_construction_witnesses,
)
from model_router.router import (
    authoring_model_id,
    resolved_authoring_provider,
    resolved_authoring_thinking,
)
from recipe_library import RecipeAdmissionGate
from recipe_library.selection import (
    BoundSelection,
    build_selection_task,
    discovered_recipe_records,
    route_brief_selection,
    selection_output_schema,
    verify_bound_selection,
)

from .cad_verification import (
    ACKNOWLEDGED_GAP_CHECK_ID,
    ARTIFACT_INTEGRITY_CHECK_ID,
    CADVerificationLoop,
    _HOLE_COUNT_WORDS,
    authoring_usage_rates,
    CheckRequirement,
    MAX_REPORT_SEQUENCE_ENTRIES,
    MAX_VISION_RESPONSE_BYTES,
    ModelUsage,
    ReauthorResult,
    VerificationContractError,
    VerificationReport,
    derive_artifact_verification_requirements,
    derive_generated_verification_requirements,
    route_verification_term,
    truthful_completion_report,
    unverified_artifact_quantitative_requirement_fragment,
    unverified_artifact_quantitative_requirements,
)
from .construction_replay import (
    CONSTRUCTION_RECORD_CONTRACT_VERSION,
    construction_record_bytes,
    create_construction_record,
    replay_construction_record,
)
from .witness_incidence import (
    WITNESS_CONTRACT_VERSION,
    WitnessContractError,
    validate_witness_manifest,
    witness_manifest_bytes,
)
from .verification_adapters import scope_artifact_integrity_check
from .generated_artifact_freeze import (
    FrozenArtifactRef,
    FrozenGeneratedArtifacts,
    GeneratedArtifactFreezeError,
    GeneratedArtifactFreezeGraph,
    GeneratedArtifactFreezeIdentity,
    OwnerPrivateArtifactStore,
)
from .generated_project import (
    GeneratedExecutionIdentity,
    GeneratedModuleSpec,
    GeneratedProjectExecutor,
)
from .generated_project_runtime import (
    GeneratedModuleBuild,
    GeneratedProjectRuntime,
    GeneratedProjectRuntimeError,
    GeneratedProjectRuntimeResult,
    generated_module_sha256,
)


GENERATED_CAD_CONTRACT_VERSION = "lattice.generated-cad-request/1"
GENERATED_CAD_ARTIFACT_CONTRACT_VERSION = "lattice.generated-cad-artifact/2"
_CALCULATION_REGISTRY = default_calculation_registry()
# Retained only as a backward-compatible spelling for saved requests and direct
# power-user routing. Normal fallback requests require no prefix.
GENERATED_CAD_OPT_IN_PREFIX = "Experimental generated CAD:"
MAX_GENERATED_CAD_BRIEF_CHARS = 4_096

# ROOM FOR REASONING, NOT FOR THE ANSWER. Gemini charges THINKING against
# max_output_tokens, so a call whose answer is a few hundred tokens still needs a budget
# sized for the thinking in front of it.
#
# Measured 2026-08-06, minutes after every tier moved to thinking=high:
#
#     stopped on its token limit after 915 characters of partial output
#     (output_tokens=8188, answer=324, thinking=7864; requested max_tokens=8192)
#
# Thinking took 96% of an 8,192 budget. Both call sites below were sized at 8,192 when
# cheap and mid ran at MEDIUM, and 16 of the first 25 parts of that run failed with
# "generated-CAD recipe selection is not_attempted: invalid_selection_output".
#
# Four times the measured spend, because 7,864 was measured on a SHORT prompt and thinking
# scales with the question rather than with the answer. The provider ceiling is 65,536 and
# a real selection object is a few hundred tokens, so this costs nothing when the model
# thinks less.
# RAISED TO THE PROVIDER CEILING, THIRD SIZE TODAY. Run 10, verbatim:
#
#     output_tokens=32763, answer=1307, thinking=31456; requested max_tokens=32768
#
# Thinking took 31,456 of 32,768 and a retaining circlip produced no source. It was 8,192
# this morning, where thinking measured 7,864 and the answer got 324; 9d2763b35 raised it to
# 32,768 on a rule stated there -- size the flat term from the LARGEST thinking spend seen.
# The rule was right and I sized it from 7,864, a figure measured on a SHORT prompt. An
# authoring prompt is not short.
#
# 65,536 is the provider's limit, so nothing above it is requestable. Every token of
# headroom is one the model MAY spend thinking rather than answering, which is why this is
# not a comfortable fix -- but a budget leaving 1,307 tokens for a CAD module is not a
# budget, and the authored source of a Geneva star wheel is 64 lines.
#
# THE REAL FIX IS A LOWER THINKING LEVEL ON THIS CALL, and it is not available here: the
# bounded transport carries no per-call thinking override, so the ceiling is the only lever
# this layer has. Recorded rather than pretended otherwise.
HIGH_THINKING_OUTPUT_TOKENS = 65_536
MAX_GENERATED_CAD_FAILURE_CHARS = 2_000
MAX_GENERATED_CAD_DIMENSION_MM = 1_000_000.0
# One request may describe a single part or a bounded collection of parts.
MAX_GENERATED_CAD_BODIES = 64
GENERATED_CAD_TOLERANCE_MM = 0.1
GENERATED_CAD_TIMEOUT_SECONDS = 300.0
# Live Cerebras headers on 2026-07-29 reported per-model limits of
# 1,000 requests / 1,000,000 tokens per minute for gpt-oss-120b and
# 500 requests / 500,000 tokens per minute for zai-glm-4.7. Four concurrent
# complete part pipelines leave substantial provider headroom while also
# bounding local CAD-kernel, render, and vision pressure. Callers may choose a
# lower value, but never raise the bounded batch contract through this API.
GENERATED_CAD_MAX_PARALLEL_PARTS = 4
MAX_GENERATED_CAD_ARTIFACT_BYTES = 64 * 1024 * 1024
DEFAULT_GENERATED_CAD_VERIFICATION_ITERATIONS = 4
DEFAULT_GENERATED_CAD_DETERMINISTIC_REPAIR_ATTEMPTS = 2
# §161: model-backed planning is the production default and must stay that way —
# it is what took the planner from 4/7 to clearing real briefs. But every
# executor test reaching `execute()` was making a live paid provider call
# (measured: one unit test at 1:40 wall / 7% CPU, ~95s of network), which is why
# the suite appeared to hang. Tests opt out explicitly, exactly as §157 isolates
# the spend ledger. Production never sets this.
OFFLINE_PLANNER_ENV = "LATTICE_OFFLINE_PLANNER"


def _planner_uses_model() -> bool:
    return os.environ.get(OFFLINE_PLANNER_ENV) != "1"
MAX_GENERATED_CAD_DETERMINISTIC_REPAIR_ATTEMPTS = 5
MAX_GENERATED_CAD_VISUAL_FEATURES = 24
GENERATED_ENGINEERING_SOURCE_PATH = "source/parts/generated_part.py"
MAX_PATCH_PROTOCOL_ATTEMPTS = 2
MAX_GENERATED_CAD_REPAIR_MODEL_CALLS = 5 * MAX_PATCH_PROTOCOL_ATTEMPTS
# The authoring model reasons before emitting its PatchBundle, and those
# reasoning tokens are billed against the same completion budget.  An 8,192
# ceiling predated that behaviour: the governed prompt routinely spent the whole
# budget reasoning and returned a response carrying no content, which the client
# surfaced as a transport error and the repair path then recorded as an
# permanently indeterminate provider call.  Honour the caller's already-bounded
# request instead; it stays below the durable reservation derived from it.
#
# The repair budget reserves a fixed number of tokens per provider call and
# settles it with ``input_tokens + output_tokens``.  ``RepairBudget.reconcile``
# charges ``min(actual, reservation)`` and reports the call as inexact when the
# reservation is overrun, which taints the whole turn's accounting.  The
# reservation is therefore not a decorative constant: it must upper-bound one
# call's *total* token cost.  Deriving it keeps that true by construction, so
# raising the completion ceiling can never silently under-reserve -- the previous
# 65,536 / 32,768 pair encoded a 32,768-token prompt allowance that was never
# written down anywhere.
GENERATED_CAD_MAX_PROMPT_TOKENS = 32_768
GENERATED_CAD_MAX_COMPLETION_TOKENS = 65_536
GENERATED_CAD_REPAIR_TOKEN_RESERVATION = (
    GENERATED_CAD_MAX_PROMPT_TOKENS + GENERATED_CAD_MAX_COMPLETION_TOKENS
)
# Default completion budget for one governed authoring call.  4,096 was chosen
# for a non-reasoning authoring model; the current one spends a large, prompt-
# dependent share of the budget reasoning before its first content token, so the
# old default returned a contentless response, surfaced as a transport error,
# and taints the reservation as an indeterminate provider call.  This is a
# ceiling, not expected usage: observed settled calls use roughly 4k tokens.
#
# The same failure recurs per model: a heavier reasoning model (zai-glm-4.7)
# exhausts 16,384 mid-thought and Cerebras reports "stopped on its token limit
# while still reasoning", which then surfaces downstream as malformed PatchBundle
# JSON because the object was truncated rather than mis-authored.  The budget is
# therefore a property of the authoring model, not a constant, and is overridable
# alongside LATTICE_AUTHORING_MODEL.  Clamped to the ceiling above so an override
# can never exceed the governed reservation.
#
# Measured 2026-07-29 against Cerebras: settled authoring calls land at 4k
# (``gpt-oss-120b``) and 6.5k-10.9k (``zai-glm-4.7``), so 16,384 already carries
# real headroom and no observed run has truncated at it.
#
# Raising the *default* was tried and reverted: at a 131,072 budget zai-glm-4.7
# still consumed the entire cap while reasoning on the same repair-prompt states
# that exhausted 32,768.  That is a runaway, not a shortfall, and no budget fixes
# it -- the remedy is decomposing the one-shot repair prompt.  The default is not
# free either: ``_reservation_cost`` reserves against ``max_tokens``, so an 8x
# default reserved 7.5x the money per call against a fail-closed spend cap.
#
# The ceiling stays above the default so a model whose need is genuinely larger
# can be given room via LATTICE_AUTHORING_MAX_TOKENS without editing code, and
# the reservation above moves with the ceiling by construction.
GENERATED_CAD_DEFAULT_COMPLETION_TOKENS = min(
    int(os.environ.get("LATTICE_AUTHORING_MAX_TOKENS", 16_384)),
    GENERATED_CAD_MAX_COMPLETION_TOKENS,
)
_REPAIR_CHECKPOINT_KEY = "generated_cad_repair"
_HOST_INPUT_MARKER = "\nLATTICE_HOST_INPUT_JSON\n"
_GENERATED_PROJECT_ALLOWED_SCOPE = "source/parts/**"
_GENERATED_PROJECT_MIN_MODULES = 2
_GENERATED_PROJECT_MAX_MODULES = 32
_GENERATED_PROJECT_MODULE_PATH_PATTERN = "source/parts/<lowercase_safe_id>.py"
_GENERATED_PROJECT_MODULE_PATH = re.compile(
    r"^source/parts/(?P<module_id>[a-z][a-z0-9_]{0,63})\.py$"
)
_GENERATED_PART_BUILDER_PLUGIN_ID = "project.generated_part_builder"
_GENERATED_PART_BUILDER_PLUGIN_VERSION = "1.0.0"
_GENERATED_PART_BUILDER_SOURCE_PATH = "source/plugins/generated_part.py"
_GENERATED_PART_BUILDER_DIAGNOSTIC = "DIAG-capability-limit-reached"
_TOOL_PLUGIN_EVIDENCE_STAGES = (
    "source_policy",
    "compile",
    "adversarial_tests",
    "acceptance_tests",
)
_TOOL_PLUGIN_GATE_FINGERPRINTS = {
    stage: content_hash(f"lattice.generated-part-builder:{stage}:v1".encode("utf-8"))
    for stage in _TOOL_PLUGIN_EVIDENCE_STAGES
}
_TOOL_PLUGIN_EXPECTED_CHECKS = {
    "source_policy": ("source-policy.untrusted-recipe-v1",),
    "compile": ("compile.generated-cad-part-builder-v1",),
    "adversarial_tests": ("reproducibility.byte-identical-artifacts-v1",),
    "acceptance_tests": ("acceptance.valid-bounded-cad-bodies-v1",),
}
_TOOL_PLUGIN_MANIFEST_TESTS = (
    "plugin.generated_part.source_policy",
    "plugin.generated_part.reproducibility",
)
_GENERATED_GEOMETRY_EVIDENCE_TYPE = "contained-geometry-inspection"
_GENERATED_DIMENSIONAL_EVIDENCE_TYPE = "contained-dimensional-geometry-inspection"
_GENERATED_DECLARED_TESTS = (
    "test-contained-execution",
    "test-source-policy",
    "test-artifact-verification",
)
_GENERATED_EXPECTED_ARTIFACTS = ("artifact-step", "artifact-stl")
_GENERATED_PUBLICATION_CHECKS: Mapping[str, CheckStatus] = {
    "source_policy": CheckStatus.PASS,
    "compilation": CheckStatus.PASS,
    "geometry": CheckStatus.PASS,
    "topology": CheckStatus.PASS,
    "identity": CheckStatus.PASS,
    "measurements": CheckStatus.PASS,
    "calculations": CheckStatus.PASS,
    "analyses": CheckStatus.NOT_REQUIRED,
    "manufacturing": CheckStatus.NOT_REQUIRED,
    "assembly": CheckStatus.NOT_REQUIRED,
    "visual": CheckStatus.NOT_EVALUATED,
    "preservation": CheckStatus.PASS,
    "reproducibility": CheckStatus.PASS,
}

_ANALYSIS_REQUIREMENT_PATTERNS = (
    re.compile(
        r"\b(?:analysis|analy[sz]e|load|force|stress|strength|stiffness|"
        r"deflection|fatigue|buckling|vibration|modal|thermal|temperature|"
        r"heat|fluid|flow|pressure|leak|torque|power|efficiency|rpm|"
        r"reliability|safety factor|factor of safety)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:withstand|resist|support|carry|rated for)\b.{0,48}"
        r"\b(?:n|kn|lbf|psi|pa|kpa|mpa|bar|rpm|nm|n-m|w|kw)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:second moment of area|section propert(?:y|ies)|"
        r"tolerance stack|root[- ]sum[- ]square|rss)\b",
        re.IGNORECASE,
    ),
)
_STANDARDS_REQUIREMENT_PATTERN = re.compile(
    r"\b(?:comply|compliance|conform|certif|regulatory|standard|"
    r"asme|astm|ansi|iso|din|mil-std|nasa-std|sae|ul)\b",
    re.IGNORECASE,
)
_ASSEMBLY_REQUIREMENT_PATTERN = re.compile(
    r"\b(?:assembly|subassembly|multi[- ](?:body|part)|multiple (?:bodies|parts)|"
    r"mate|joint|interface|interference|collision|motion state|"
    r"assembly sequence|component transform|independently regenerable parts?)\b",
    re.IGNORECASE,
)
_MANUFACTURING_REQUIREMENT_PATTERN = re.compile(
    r"\b(?:manufactur(?:e|ed|ing|able|ability)?|machin(?:e|ed|ing|able)?|"
    r"milling|turning|lathe|drill|ream|"
    r"3d print|printable|additive|fdm|sla|cast|mold|weld|sheet metal|"
    r"bend|forming|forging|tool access|draft angle|surface finish|"
    r"minimum wall|wall thickness|stock|procurement)\b",
    re.IGNORECASE,
)
_MASS_PROPERTY_REQUIREMENT_PATTERN = re.compile(
    r"\b(?:mass|center of mass|centre of mass|moment of inertia|"
    r"inertia tensor|density)\b",
    re.IGNORECASE,
)
# Wording that asserts BEHAVIOUR or PERFORMANCE, which a static solid cannot prove.
#
# Two kinds of pattern were removed here, both category errors of the same shape as
# routing `x` and `by` as geometric claims:
#
# 1. **Bare normative modality** -- `must`, `shall`, `should`. These are the
#    canonical requirement verbs of every ISO/IEEE specification ever written.
#    Measured 2026-07-30: the planner emits
#        "The plate shall have a length of 600 mm."
#    which is the MOST measurable claim possible, and it was classified behavioural
#    purely because of the word `shall`. Every requirement the planner writes
#    contains `shall`, so every requirement was behavioural and no part could ever
#    publish. That is the root cause of "no prompt ever produces a part".
#
#    Behaviour lives in the PREDICATE, not the modal verb. "shall have a length of
#    600 mm" is dimensional; "shall withstand 500 N" is behavioural. The verb
#    `withstand` is what makes the difference, and the action-verb patterns below
#    already catch it.
#
# 2. **Bare `that`/`which`, and `for`/`to` followed by any word.** These matched
#    grammar, not claims -- "to the" and "for a" occur in almost every English
#    sentence. They were the imprecise duplicates of the two patterns that follow,
#    which detect a relative clause or a purpose clause by its ACTION VERB. Keeping
#    the precise forms preserves the detection; keeping the broad forms refused
#    everything and so detected nothing.
#
# Genuine behavioural and quality wording is unchanged and still fails closed:
# capability phrases, relative clauses with an action verb, purpose clauses with an
# action verb, and unverifiable quality adjectives. `test_behavioral_wording.py`
# asserts each of those still matches, so this cannot silently become a weakening.
_NON_INSPECTION_REQUIREMENT_PATTERNS = (
    # Capability and purpose. `capable of`, `able to`, `intended to`, `so that`,
    # `in order to` each assert what the part DOES. Bare modality is excluded.
    re.compile(
        r"\b(?:capable of|able to|intended to|so that|in order to)\b",
        re.IGNORECASE,
    ),
    re.compile(
        # `is`/`are` deliberately absent: "a plate that IS 600 mm long" is
        # dimensional, while "a collar that is self-locking" is caught by the
        # quality-adjective pattern below. Including them here matched both.
        r"\b(?:that|which)\s+(?:can|will|must|shall|should|"
        r"acts?|allows?|absorbs?|actuates?|aligns?|carries?|clamps?|"
        r"closes?|controls?|converts?|damps?|drives?|engages?|fastens?|"
        r"guides?|grips?|holds?|joins?|locks?|mates?|mounts?|moves?|"
        r"opens?|positions?|prevents?|pumps?|regulates?|releases?|"
        r"retains?|returns?|rotates?|seals?|slides?|supports?|"
        r"transfers?|transmits?|unlocks?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        # Gerunds included: "for mounting the motor" asserts purpose exactly as
        # "to mount the motor" does, and the stem-only form let every gerund
        # through.
        r"\b(?:to|for)\s+(?:absorb|actuate|align|allow|carry|clamp|close|"
        r"control|convert|damp|drive|engage|fasten|guide|grip|hold|join|"
        r"lock|mate|mount|move|open|position|prevent|pump|regulate|"
        r"release|retain|return|rotate|seal|slide|support|transfer|"
        r"transmit|unlock)(?:s|es|ing)?\b",
        re.IGNORECASE,
    ),
    # Performance and fitness adjectives. Unverifiable from a rendered solid, and
    # genuinely claims about behaviour in service.
    re.compile(
        r"\b(?:self[- ](?:actuating|aligning|cleaning|closing|engaging|"
        r"locking|lubricating|opening|releasing|retaining)|"
        r"air[- ]?tight|corrosion[- ]?resistant|durable|ergonomic|"
        r"fire[- ]?proof|leak[- ]?proof|quiet|reliable|safe|"
        r"tamper[- ]?proof|water[- ]?proof|weather[- ]?proof)\b",
        re.IGNORECASE,
    ),
    # Load, motion and duty wording: a static solid cannot show it withstands,
    # rotates at, or survives anything. Added because dropping bare modality means
    # "shall withstand 500 N" must still be caught on its PREDICATE.
    re.compile(
        r"\b(?:withstand|withstands|sustain|sustains|resist|resists|"
        r"support(?:s)?\s+(?:a\s+)?(?:load|force|weight|torque)|"
        r"operat(?:e|es|ing)|perform(?:s|ance)?|endur(?:e|es|ance)|"
        r"fatigue|lifetime|service life|duty cycle|rpm|"
        r"cycles?\s+(?:per|of)|efficiency|throughput|flow rate|pressure rating|"
        r"temperature rating|load rating|watertight|sealed against)\b",
        re.IGNORECASE,
    ),
)
_HOST_CONSTRAINT_BASES = frozenset(
    {
        # The allocator's own DimensionBasis vocabulary.
        "stated",
        "derived",
        "assumed",
        # Plus the host's, deliberately outside it: a minimum wall is neither
        # stated by the requester nor assumed by a model, it is a certified
        # versioned rule. An unrecognised value means the two sides have drifted,
        # and drift is exactly what must not pass silently.
        "policy_default",
    }
)


_SUPPORTED_INSPECTION_METHODS = frozenset(
    {
        "contained geometry inspection",
        "dimensional inspection",
        "inspection",
        "visual inspection",
    }
)
_GEOMETRY_INSPECTION_TOKENS = frozenset(
    {
        "abstract",
        "angular",
        "arc",
        "arched",
        "asymmetric",
        "axis",
        "bevel",
        "beveled",
        "block",
        "bore",
        "boss",
        "box",
        "bracket",
        "chamfer",
        "chamfered",
        "circular",
        "closed",
        "concave",
        "cone",
        "conical",
        "continuous",
        "convex",
        "cube",
        "cubic",
        "curved",
        "cylinder",
        "cylindrical",
        "decorative",
        "diameter",
        "dimension",
        "dimensions",
        "elliptical",
        "envelope",
        "external",
        "extruded",
        "feature",
        "features",
        "fillet",
        "filleted",
        "flat",
        "footprint",
        "form",
        "geometric",
        "geometry",
        "groove",
        "grooved",
        "hex",
        "hexagonal",
        "hole",
        "holes",
        "hollow",
        "internal",
        "lobe",
        "lobed",
        "lobes",
        "lofted",
        "long",
        "mounting",
        "mm",
        "open",
        "opening",
        "openings",
        "overall",
        "oval",
        "pattern",
        "plate",
        "polygonal",
        "pitch",
        "profile",
        "radius",
        "rectangular",
        "rib",
        "ribbed",
        "ribs",
        "ring",
        "round",
        "rounded",
        "sculpted",
        "sculptural",
        "shell",
        "short",
        "size",
        "single",
        "slot",
        "slotted",
        "slots",
        "solid",
        "sphere",
        "spherical",
        "spline",
        "square",
        "symmetric",
        "tall",
        "taper",
        "tapered",
        "thick",
        "thin",
        "three",
        "teeth",
        "tooth",
        "triangular",
        "torsion",
        "twist",
        "twisted",
        "unfamiliar",
        "wide",
        "vase",
    }
)
_GEOMETRY_INSPECTION_IGNORED_TOKENS = frozenset(
    {
        "a",
        "an",
        "and",
        "as",
        "build",
        "by",
        "create",
        "design",
        "generate",
        "having",
        "make",
        "model",
        "of",
        "one",
        "produce",
        "the",
        "with",
        "x",
    }
)
_STATIC_BODY_FORM_TOKENS = frozenset(
    {
        "block",
        "box",
        "bracket",
        "cone",
        "cube",
        "cylinder",
        "form",
        "geometry",
        "plate",
        "profile",
        "ring",
        "shape",
        "shell",
        "solid",
        "sphere",
        "vase",
    }
)
_STATIC_FEATURE_TOKENS = frozenset(
    {
        "arc",
        "axis",
        "bevel",
        "bore",
        "boss",
        "chamfer",
        "fillet",
        "groove",
        "hole",
        "lobe",
        "opening",
        "rib",
        "slot",
        "spline",
        "taper",
        "teeth",
        "tooth",
    }
)
_STATIC_SHAPE_MODIFIER_TOKENS = frozenset(
    {
        "angular",
        "arched",
        "asymmetric",
        "circular",
        "concave",
        "conical",
        "continuous",
        "convex",
        "cubic",
        "curved",
        "cylindrical",
        "elliptical",
        "hex",
        "hexagonal",
        "lobed",
        "lofted",
        "oval",
        "polygonal",
        "rectangular",
        "ribbed",
        "round",
        "rounded",
        "slotted",
        "spherical",
        "square",
        "symmetric",
        "tapered",
        "triangular",
        "twisted",
    }
)
_STATIC_APPEARANCE_TOKENS = frozenset(
    {
        "abstract",
        "decorative",
        "sculpted",
        "sculptural",
    }
)
_STATIC_DIMENSION_TOKENS = frozenset(
    {
        "diameter",
        "dimension",
        "dimensions",
        "envelope",
        "footprint",
        "long",
        "mm",
        "overall",
        "pitch",
        "radius",
        "size",
        "tall",
        "thick",
        "thin",
        "wide",
    }
)
_GENERATED_NUMBER_PATTERN = r"(?:\d+(?:\.\d+)?|\.\d+)"
_GENERATED_RADIAL_BLADE_COUNT_CLAIM = re.compile(
    rf"(?<![\w.])({_GENERATED_NUMBER_PATTERN})\s*(?:[- ]\s*)?"
    r"(?:radial\s+)?(?:blades?|vanes?)\b",
    re.IGNORECASE,
)
_GENERATED_RADIAL_BLADE_SWEEP_CLAIM = re.compile(
    rf"\b(?:blades?|vanes?)\b[^.;]{{0,80}}?\b(?:swept|sweep(?:\s+angle)?)\b"
    rf"[^.;\d]{{0,32}}({_GENERATED_NUMBER_PATTERN})\s*(?:deg(?:rees?)?|°)\b",
    re.IGNORECASE,
)
_STATIC_COUNT_WORDS = frozenset(
    {
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "eleven",
        "twelve",
        "thirteen",
        "fourteen",
        "fifteen",
        "sixteen",
        "seventeen",
        "eighteen",
        "nineteen",
        "twenty",
        "thirty",
        "forty",
        "fifty",
        "sixty",
        "seventy",
        "eighty",
        "ninety",
    }
)
_PREFIX = re.compile(
    r"^\s*(?:experimental\s+generated\s+cad|/generated-cad)\s*:\s*",
    re.IGNORECASE,
)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

# CLASSIFY ON THE MACHINE-SHAPED ID, BEFORE THE ENGLISH AROUND IT.
#
# These are consulted FIRST because the table below matches prose, and prose that a
# rule author wrote will collide with words the table reserves. Measured 2026-07-31
# against a real bench run, the part that burned all three deterministic repair
# attempts failed on exactly one reason:
#
#   "design intent design-intent-cnc-min-wall: CNC wall measured 0.0753 mm;
#    expected at least 1 mm"
#
# That matched NOTHING: the rule id says `min-wall`, the manufacturing pattern says
# "minimum wall". It fell through to RUNTIME_EXCEPTION and was handed the CAD-kernel
# topology prompt -- so a wall-thickness violation was repaired as a topology defect
# three times, and the measured wall came back byte-identical each time because the
# author was never told what was actually wrong. Its three dimensional assertions all
# PASSED, which is the `score=(1, 0.0)` in the exhaustion message: one failure, zero
# dimensional violation.
#
# Every design-intent finding is emitted in the form "design intent design-intent-
# <rule>: <prose>", so the id prefix is a reliable anchor where the prose is not. The
# honest class is MANUFACTURING_RULE_FAILURE: each of these is a machine-checkable
# process rule with a citation, severity and responsible features, which is precisely
# what the manufacturing repair prompt asks the author to address.
#
# Neighbouring collisions this ordering also settles, both verified by running the
# real classifier: "declared material 6061-T6 could not be verified" matched "mate"
# inside "MATErial", and "STL mesh is not closed: 32 edges lack an opposite mate"
# sent a non-manifold solid to the ASSEMBLY INTERFERENCE prompt.
_STRUCTURED_DIAGNOSTIC_PATTERNS: tuple[tuple[DiagnosticClass, tuple[str, ...]], ...] = (
    (
        # ORDERED FIRST ON PURPOSE: PREFER THE CONVERGENT SIGNAL.
        #
        # `_deterministic_repair_prompt_kind` joins EVERY failure reason into one
        # string, so a part that misses its bounding box AND a wall rule is
        # classified by whichever entry matches the concatenation first. Measured
        # across 464 retained run records: putting the rule entry first re-routed 11
        # such mixed failures away from the dimensional prompt -- trading a real
        # 16 mm bbox miss, which has populated `assertion_failures` and a delta the
        # author can converge on, for a wall that misses by 7e-15 mm and cannot be
        # converged on at all.
        #
        # This matches the EMITTED assertion form, `"<fact> measured <v>; expected
        # <op> <n> with tolerance <t>"` (generation_loop.engine). Anchoring on
        # "with tolerance" rather than on "expected" keeps it clear of the rule
        # prose, which also says "expected at least 1 mm".
        DiagnosticClass.DIMENSIONAL_FAILURE,
        (" with tolerance ",),
    ),
    (
        # A CALL THAT DOES NOT EXIST IS A SOURCE DEFECT, NOT A TOPOLOGY DEFECT.
        #
        # The execution failure is emitted as "contained CAD execution failed
        # ({status}/{error_type}): ...", so the error type is a guaranteed structured
        # token -- the same kind of anchor as the rule id below. `TYPE_ERROR` already
        # exists and already routes to the source-policy prompt, but nothing ever
        # produced it: a TypeError matched no pattern, fell through to
        # RUNTIME_EXCEPTION and was handed the CAD-kernel topology prompt. So an
        # author that wrote `extrude(centered=...)`, or called a method the class does
        # not have, was told to go fix the topology of a solid that was never built.
        #
        # Note the existing ImportError/SyntaxError routings are already correct for
        # exactly this reason -- "importerror" and "modulenotfound" happen to be in
        # the IMPORT_ERROR patterns. That was accidental and incomplete; this finishes
        # it deliberately. The trailing ")" keeps it bound to the emitted form.
        DiagnosticClass.TYPE_ERROR,
        ("/typeerror)", "/attributeerror)"),
    ),
    (
        DiagnosticClass.MANUFACTURING_RULE_FAILURE,
        ("design intent design-intent-",),
    ),
    (
        # A mesh that is not closed is a TOPOLOGY defect. It reaches the assembly
        # prompt only because the phrase for an unpaired half-edge is "opposite
        # mate", which is a genuine whole word -- word boundaries do not help here.
        DiagnosticClass.INVALID_SOLID,
        (
            "lack an opposite mate",
            "mesh is not closed",
            "not one valid watertight",
            "watertight verification failed",
        ),
    ),
)

_DIAGNOSTIC_PATTERNS: tuple[tuple[DiagnosticClass, tuple[str, ...]], ...] = (
    (
        DiagnosticClass.OUTPUT_SCHEMA_VIOLATION,
        (
            "output schema",
            "patchbundle",
            "protocol",
            "json",
            "construction witness declaration",
        ),
    ),
    (
        DiagnosticClass.SOURCE_POLICY_VIOLATION,
        ("source policy", "source-policy", "forbidden syntax", "policy validation"),
    ),
    (
        DiagnosticClass.SYNTAX_ERROR,
        ("syntaxerror", "syntax error", "compile error"),
    ),
    (
        DiagnosticClass.IMPORT_ERROR,
        ("importerror", "modulenotfound", "missing dependency"),
    ),
    (
        DiagnosticClass.ASSEMBLY_MATE_FAILURE,
        ("assembly", "mate", "joint"),
    ),
    (
        DiagnosticClass.STATIC_COLLISION,
        ("interference", "collision", "penetration", "clearance"),
    ),
    (
        DiagnosticClass.MANUFACTURING_RULE_FAILURE,
        (
            "manufacturing",
            "minimum wall",
            "tool access",
            "draft angle",
            "printability",
        ),
    ),
    (
        DiagnosticClass.DIMENSIONAL_FAILURE,
        ("dimension", "envelope", "tolerance", "bounding box", "measurement"),
    ),
    (
        DiagnosticClass.UNIT_FAILURE,
        ("unit mismatch", "wrong units"),
    ),
    (
        DiagnosticClass.MASS_PROPERTY_FAILURE,
        ("mass propert", "center of mass", "moment of inertia"),
    ),
    (
        DiagnosticClass.VISUAL_OMISSION,
        ("visual", "render", "camera", "occlusion", "not visibly"),
    ),
    (
        DiagnosticClass.INVALID_SOLID,
        (
            "kernel",
            "topology",
            "invalid solid",
            "non-manifold",
            "self-intersection",
            "empty geometry",
            "body count",
        ),
    ),
    (
        DiagnosticClass.TIMEOUT,
        ("timeout", "deadline elapsed", "timed out"),
    ),
    (
        DiagnosticClass.MEMORY_EXHAUSTION,
        ("memory", "resource exhausted"),
    ),
    (
        DiagnosticClass.NONDETERMINISTIC_RESULT,
        ("nondeterministic", "reproducibility"),
    ),
    (
        DiagnosticClass.ARTIFACT_HASH_MISMATCH,
        ("hash mismatch", "artifact changed", "binding is invalid"),
    ),
    (
        DiagnosticClass.EVIDENCE_MISSING,
        ("evidence missing", "omitted evidence", "unverified"),
    ),
    (
        DiagnosticClass.CAPABILITY_LIMIT_REACHED,
        ("capability limit", "unsupported capability"),
    ),
)

# Tokens that carry NO CLAIM about geometry: articles, copulas, prepositions,
# conjunctions, and the dimension separators the brief format itself mandates.
#
# These were being routed as unverifiable GEOMETRIC claims, which is a category
# error rather than strictness. Measured 2026-07-30 on an ordinary brief:
#
#   '600 mm by 400 mm by 20 mm'  -> unverifiable: ['by']
#   'overall 600 x 400 x 20 mm'  -> unverifiable: ['x']
#
# `_OVERALL_DIMENSIONS` REQUIRES the form `N x M x K mm` (or `by`), so every brief
# stating an envelope generated an obligation it could never discharge: the system
# rejected the syntax it mandates. That is why varied prompts failed for weeks
# regardless of content -- prompt wording cannot escape a required format.
#
# Removing these is NOT a weakening of the gate. "the" makes no assertion about a
# solid, so demanding geometric evidence for it proves nothing and blocks
# everything. CONTENT words are untouched: a material, a treatment, or an
# unverifiable adjective like "sturdy" still produces an obligation, because those
# really are claims that geometry cannot settle. Tests assert exactly that.
_NON_CLAIM_TOKENS = frozenset(
    {
        # dimension separators the mandated envelope format contains
        "x", "by",
        # articles and determiners
        "a", "an", "the", "its", "each", "every", "all", "both", "this", "these",
        # copulas and auxiliaries
        "is", "are", "be", "been", "being", "was", "were", "shall", "should",
        "must", "will", "has", "have", "having",
        # prepositions and conjunctions
        "of", "to", "in", "on", "at", "for", "from", "as", "into", "onto", "per",
        "and", "or", "but", "then", "than", "that", "which", "where", "when",
        # quantity words that are not geometry and are already covered by the
        # measured envelope
        "no", "none", "overall", "total", "long", "wide", "deep", "thick", "tall",
        "high", "wide", "length", "width", "height", "depth", "thickness", "size",
        "dimension", "dimensions", "mm", "millimetre", "millimeter",
        # generic referents
        "part", "component", "piece", "item", "body", "single", "one",
    }
)


def _semantic_property_obligations(brief: str) -> tuple[str, ...]:
    """Words in *brief* that assert something geometry cannot verify.

    Grammatical tokens are excluded by `_NON_CLAIM_TOKENS`: they assert nothing, so
    an obligation on them is unsatisfiable by construction rather than strict.
    Content words are unchanged.
    """

    obligations = (
        f"{route}:{word}:not_verifiable"
        for phrase in _VISUAL_FEATURE_SEPARATOR.split(brief)
        for word in _VISUAL_FEATURE_WORD.findall(
            _VISUAL_FEATURE_PREFIX.sub("", phrase.strip()).casefold()
        )
        if word not in _NON_CLAIM_TOKENS
        for route in (route_verification_term(word),)
        if route in {"material", "not_verifiable", "treatment"}
    )
    return tuple(dict.fromkeys(obligations))


def _implied_process(brief: str) -> str:
    """Return an explicit process or ``unknown``; retained for compatibility."""

    return infer_manufacturing_process(brief).process


def _manufacturing_process_fields(brief: str) -> dict[str, object]:
    inference = infer_manufacturing_process(brief)
    return {
        "process": inference.process,
        "process_source": inference.status,
        "process_evidence": inference.evidence,
    }


_VISUAL_FEATURE_SEPARATOR = re.compile(
    r"\s*(?:[,;]|\b(?:with|and|include|including|while|plus)\b)\s*",
    re.IGNORECASE,
)
_VISUAL_FEATURE_WORD = re.compile(r"[a-z0-9]+", re.IGNORECASE)
_VISUAL_FEATURE_PREFIX = re.compile(
    r"^(?:please\s+)?(?:generate|create|make|build|design|model|sculpt)\s+"
    r"(?:a|an|the)?\s*",
    re.IGNORECASE,
)


class GeneratedCadRequestError(ValueError):
    """An explicit generated-CAD request is absent, ambiguous, or unsafe."""


class GeneratedCadExecutionError(RuntimeError):
    """Contained generation did not produce a publishable, conforming solid."""

    def __init__(
        self,
        message: str,
        *,
        model_usage: Sequence[ModelUsage] = (),
        model_usage_tainted: bool = False,
        verification_report: Mapping[str, Any] | None = None,
        capability_limit: Mapping[str, Any] | None = None,
        repairable: bool = True,
    ) -> None:
        if not isinstance(model_usage_tainted, bool):
            raise TypeError("generated-CAD model usage taint must be boolean")
        if not isinstance(repairable, bool):
            raise TypeError("generated-CAD repairability must be boolean")
        normalized_limit: dict[str, Any] | None = None
        if capability_limit is not None:
            if not isinstance(capability_limit, Mapping):
                raise TypeError("generated-CAD capability limit must be an object")
            try:
                normalized = json.loads(
                    json.dumps(
                        dict(capability_limit),
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    )
                )
            except (TypeError, ValueError) as exc:
                raise TypeError("generated-CAD capability limit must be strict JSON") from exc
            required = {
                "requirements_passed",
                "requirements_failed",
                "requirements_unverified",
                "last_accepted_revision",
                "best_failed_candidate",
                "blocking_diagnostics",
                "suggested_human_action",
                "safe_partial_artifacts",
            }
            string_lists = (
                "requirements_passed",
                "requirements_failed",
                "requirements_unverified",
                "blocking_diagnostics",
            )
            if (
                not isinstance(normalized, dict)
                or set(normalized) != required
                or any(
                    not isinstance(normalized[name], list)
                    or len(normalized[name]) != len(set(normalized[name]))
                    or any(not isinstance(item, str) or not item for item in normalized[name])
                    for name in string_lists
                )
                or not isinstance(normalized["last_accepted_revision"], str)
                or not normalized["last_accepted_revision"]
                or (
                    normalized["best_failed_candidate"] is not None
                    and (
                        not isinstance(normalized["best_failed_candidate"], str)
                        or not normalized["best_failed_candidate"]
                    )
                )
                or not isinstance(normalized["suggested_human_action"], str)
                or not normalized["suggested_human_action"]
                or not isinstance(normalized["safe_partial_artifacts"], bool)
            ):
                raise TypeError("generated-CAD capability limit is invalid")
            requirement_sets = [
                set(normalized[name])
                for name in (
                    "requirements_passed",
                    "requirements_failed",
                    "requirements_unverified",
                )
            ]
            if any(
                requirement_sets[left] & requirement_sets[right]
                for left, right in ((0, 1), (0, 2), (1, 2))
            ):
                raise TypeError("generated-CAD capability-limit requirement sets must be disjoint")
            normalized_limit = normalized
        super().__init__(message)
        self.model_usage = tuple(model_usage)
        self.model_usage_tainted = model_usage_tainted
        self.verification_report = (
            dict(verification_report) if verification_report is not None else None
        )
        self.capability_limit = normalized_limit
        self.repairable = repairable


def _capability_limit_mapping(
    result: CapabilityLimitResult,
) -> dict[str, Any]:
    return {
        "requirements_passed": list(result.requirements_passed),
        "requirements_failed": list(result.requirements_failed),
        "requirements_unverified": list(result.requirements_unverified),
        "last_accepted_revision": result.last_accepted_revision,
        "best_failed_candidate": result.best_failed_candidate,
        "blocking_diagnostics": list(result.blocking_diagnostics),
        "suggested_human_action": result.suggested_human_action,
        "safe_partial_artifacts": result.safe_partial_artifacts,
    }


def is_generated_cad_opt_in(text: str) -> bool:
    """Return whether ``text`` uses the legacy direct-routing marker."""

    return isinstance(text, str) and _PREFIX.match(text) is not None


def _thaw_json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json_value(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_json_value(child) for child in value]
    return value


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(
            _thaw_json_value(value),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise GeneratedCadRequestError("generated-CAD request must be strict JSON") from exc


def _record_failed_vision_response(
    workspace: GeneratedEngineeringWorkspace,
    *,
    execution_id: str,
    model_id: str,
    raw_response: str,
    diagnostic: str,
) -> tuple[str, str]:
    """Durably retain one bounded rejected response without accepting it."""

    try:
        response_bytes = raw_response.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise GeneratedCadExecutionError(
            "failed vision response could not be retained as UTF-8"
        ) from exc
    if not response_bytes or len(response_bytes) > MAX_VISION_RESPONSE_BYTES:
        raise GeneratedCadExecutionError(
            "failed vision response could not be retained within its byte bound"
        )
    response_sha256 = hashlib.sha256(response_bytes).hexdigest()
    record_id = hashlib.sha256(
        _canonical(
            {
                "diagnostic": diagnostic,
                "execution_id": execution_id,
                "model_id": model_id,
                "response_sha256": response_sha256,
            }
        )
    ).hexdigest()[:24]
    response_relative = f"logs/vision/failure-{record_id}.response.txt"
    metadata_relative = f"logs/vision/failure-{record_id}.json"
    workspace._begin_operation("record-failed-vision-response")
    workspace._write_atomic(workspace.root / response_relative, response_bytes)
    workspace._write_atomic(
        workspace.root / metadata_relative,
        _canonical(
            {
                "byte_count": len(response_bytes),
                "diagnostic": diagnostic,
                "execution_id": execution_id,
                "model_id": model_id,
                "response_path": response_relative,
                "response_sha256": response_sha256,
                "schema": "lattice.vision-response-failure/v1",
                "status": "not_attempted",
            }
        ),
    )
    workspace._commit(workspace.manifest)
    return response_relative, metadata_relative


_REJECTED_OUTPUT_EXCERPT_CHARS = 220


def _rejected_output_excerpt(text: object) -> str:
    """Describe a rejected model response without accepting or trusting it.

    Reports the total length and an escaped head and tail.  The tail matters as
    much as the head: a completion truncated by its token limit and one that was
    genuinely mis-authored can share an identical opening.
    """

    if not isinstance(text, str):
        return f"<{type(text).__name__}, not text>"
    if not text:
        return "<empty>"
    head = text[:_REJECTED_OUTPUT_EXCERPT_CHARS]
    tail = text[-_REJECTED_OUTPUT_EXCERPT_CHARS :] if len(text) > _REJECTED_OUTPUT_EXCERPT_CHARS else ""
    rendered = f"({len(text)} chars) head={head!r}"
    if tail:
        rendered += f" tail={tail!r}"
    return rendered


def _implementation_fingerprint(value: object) -> dict[str, str]:
    """Hash trusted implementation bytes without retaining host-local paths."""

    target = value if inspect.isfunction(value) or inspect.isclass(value) else type(value)
    module = str(getattr(target, "__module__", ""))
    qualname = str(getattr(target, "__qualname__", getattr(target, "__name__", "")))
    payload = b""
    source_path = inspect.getsourcefile(target)
    if source_path is not None:
        try:
            path = Path(source_path)
            if path.is_file() and not path.is_symlink():
                payload = path.read_bytes()
        except OSError:
            payload = b""
    if not payload:
        try:
            payload = inspect.getsource(target).encode("utf-8")
        except (OSError, TypeError):
            payload = f"{module}:{qualname}".encode("utf-8")
    return {
        "implementation_sha256": hashlib.sha256(payload).hexdigest(),
        "module": module,
        "qualname": qualname,
    }


def _implementation_tree_fingerprint(value: object) -> dict[str, str]:
    """Hash every Python source file in an implementation's top-level package."""

    target = value if inspect.isfunction(value) or inspect.isclass(value) else type(value)
    module = str(getattr(target, "__module__", ""))
    source_path = inspect.getsourcefile(target)
    if source_path is None or not module:
        return {
            **_implementation_fingerprint(value),
            "tree_fallback": "source-unavailable",
        }
    path = Path(source_path)
    package_root = path.parent
    for _ in range(max(len(module.split(".")) - 2, 0)):
        package_root = package_root.parent
    if (
        not package_root.is_dir()
        or package_root.is_symlink()
        or not (package_root / "__init__.py").is_file()
    ):
        return {
            **_implementation_fingerprint(value),
            "tree_fallback": "package-unavailable",
        }

    digest = hashlib.sha256()
    count = 0
    try:
        sources = sorted(
            candidate
            for candidate in package_root.rglob("*.py")
            if candidate.is_file() and not candidate.is_symlink()
        )
        for candidate in sources:
            relative = candidate.relative_to(package_root).as_posix().encode("utf-8")
            payload = candidate.read_bytes()
            digest.update(len(relative).to_bytes(8, "big"))
            digest.update(relative)
            digest.update(len(payload).to_bytes(8, "big"))
            digest.update(payload)
            count += 1
    except (OSError, ValueError):
        return {
            **_implementation_fingerprint(value),
            "tree_fallback": "package-read-failed",
        }
    return {
        "implementation_tree_sha256": digest.hexdigest(),
        "package": module.split(".", 1)[0],
        "python_file_count": str(count),
    }


def _implementation_resource_tree_fingerprint(value: object) -> dict[str, str]:
    """Hash trusted package source plus static generator/recipe resources."""

    target = value if inspect.isfunction(value) or inspect.isclass(value) else type(value)
    module = str(getattr(target, "__module__", ""))
    source_path = inspect.getsourcefile(target)
    if source_path is None or not module:
        return {
            **_implementation_fingerprint(value),
            "resource_tree_fallback": "source-unavailable",
        }
    package_root = Path(source_path).parent
    for _ in range(max(len(module.split(".")) - 2, 0)):
        package_root = package_root.parent
    if (
        not package_root.is_dir()
        or package_root.is_symlink()
        or not (package_root / "__init__.py").is_file()
    ):
        return {
            **_implementation_fingerprint(value),
            "resource_tree_fallback": "package-unavailable",
        }

    included_suffixes = frozenset({".json", ".py", ".toml", ".txt", ".yaml", ".yml"})
    digest = hashlib.sha256()
    count = 0
    try:
        resources = sorted(
            candidate
            for candidate in package_root.rglob("*")
            if candidate.is_file()
            and not candidate.is_symlink()
            and candidate.suffix.casefold() in included_suffixes
            and "__pycache__" not in candidate.parts
        )
        for candidate in resources:
            relative = candidate.relative_to(package_root).as_posix().encode("utf-8")
            payload = candidate.read_bytes()
            digest.update(len(relative).to_bytes(8, "big"))
            digest.update(relative)
            digest.update(len(payload).to_bytes(8, "big"))
            digest.update(payload)
            count += 1
    except (OSError, ValueError):
        return {
            **_implementation_fingerprint(value),
            "resource_tree_fallback": "package-read-failed",
        }
    return {
        "implementation_resource_tree_sha256": digest.hexdigest(),
        "package": module.split(".", 1)[0],
        "resource_file_count": str(count),
    }


def _cache_identity_value(value: object, *, label: str) -> object:
    """Normalize an explicit non-secret cache identity to strict JSON."""

    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise GeneratedCadRequestError(f"{label} cache identity contains a non-finite number")
        return value
    if isinstance(value, Enum):
        return _cache_identity_value(value.value, label=label)
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise GeneratedCadRequestError(f"{label} cache identity keys must be strings")
        return {
            key: _cache_identity_value(child, label=label) for key, child in sorted(value.items())
        }
    if isinstance(value, (list, tuple)):
        return [_cache_identity_value(child, label=label) for child in value]
    raise GeneratedCadRequestError(f"{label} must declare a bounded JSON cache identity")


def _declared_cache_identity(value: object) -> object | None:
    declared = getattr(value, "generated_cad_cache_identity", None)
    if declared is None:
        return None
    identity = declared() if callable(declared) else declared
    return _cache_identity_value(
        identity,
        label=type(value).__qualname__,
    )


def _has_callable_instance_state(value: object) -> bool:
    try:
        if vars(value):
            return True
    except TypeError:
        pass
    for owner in type(value).__mro__:
        slots = owner.__dict__.get("__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for slot in slots:
            if slot not in {"__dict__", "__weakref__"} and hasattr(value, slot):
                return True
    return False


def _execution_callable_fingerprint(value: object) -> dict[str, str]:
    """Bind callable code and immutable behavior configuration."""

    declared = _declared_cache_identity(value)
    if not callable(value) and declared is None:
        raise GeneratedCadRequestError(
            "execution tool adapter must declare generated_cad_cache_identity"
        )
    if isinstance(value, functools.partial):
        payload: dict[str, object] = {
            "args": _cache_identity_value(
                value.args,
                label="partial arguments",
            ),
            "callable_kind": "partial",
            "keywords": _cache_identity_value(
                value.keywords or {},
                label="partial keywords",
            ),
            "target": _execution_callable_fingerprint(value.func),
        }
    elif inspect.ismethod(value):
        payload = {
            "callable_kind": "bound-method",
            "implementation": _implementation_fingerprint(value.__func__),
        }
        if declared is None and _has_callable_instance_state(value.__self__):
            raise GeneratedCadRequestError(
                "stateful bound execution tools must declare generated_cad_cache_identity"
            )
    elif inspect.isfunction(value):
        if value.__closure__ and declared is None:
            raise GeneratedCadRequestError(
                "closure execution tools must declare generated_cad_cache_identity"
            )
        payload = {
            "callable_kind": "function",
            "defaults": _cache_identity_value(
                value.__defaults__ or (),
                label=f"{value.__qualname__} defaults",
            ),
            "implementation": _implementation_fingerprint(value),
            "keyword_defaults": _cache_identity_value(
                value.__kwdefaults__ or {},
                label=f"{value.__qualname__} keyword defaults",
            ),
        }
    elif inspect.isclass(value):
        payload = {
            "callable_kind": "class",
            "implementation": _implementation_fingerprint(value),
        }
    else:
        if declared is None and _has_callable_instance_state(value):
            raise GeneratedCadRequestError(
                "stateful execution tool adapters must declare generated_cad_cache_identity"
            )
        payload = {
            "callable_kind": "instance",
            "implementation": _implementation_fingerprint(value),
        }
    if declared is not None:
        payload["declared_identity"] = declared
    implementation = _implementation_fingerprint(value)
    return {
        "behavior_sha256": hashlib.sha256(_canonical(payload)).hexdigest(),
        "module": implementation["module"],
        "qualname": implementation["qualname"],
    }


def _distribution_versions() -> dict[str, str]:
    values: dict[str, str] = {}
    for distribution in (
        "cadquery",
        "cadquery-ocp",
        "numpy",
        "scipy",
        "trimesh",
        "vtk",
        "lattice-agent-orchestrator",
        "lattice-cad-runner",
        "lattice-generation-loop",
    ):
        try:
            values[distribution] = importlib_metadata.version(distribution)
        except importlib_metadata.PackageNotFoundError:
            values[distribution] = "workspace-unversioned"
    return values


def _runtime_identity() -> dict[str, object]:
    return {
        "architecture": platform.machine(),
        "implementation": platform.python_implementation(),
        "kernel_release": platform.release(),
        "kernel_system": platform.system(),
        "python_cache_tag": sys.implementation.cache_tag,
        "python_version": list(sys.version_info[:3]),
    }


def _request_sha256(
    *,
    brief: str,
    overall_size_mm: tuple[float, float, float] | None,
    tolerance_mm: float | None,
) -> str:
    return hashlib.sha256(
        _canonical(
            {
                "brief": brief,
                "contract_version": GENERATED_CAD_CONTRACT_VERSION,
                "overall_size_mm": (list(overall_size_mm) if overall_size_mm is not None else None),
                "tolerance_mm": tolerance_mm,
            }
        )
    ).hexdigest()


def _bounded_regular_file_sha256(path: Path) -> tuple[str, int]:
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    digest = hashlib.sha256()
    size = 0
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or not 0 < before.st_size <= MAX_GENERATED_CAD_ARTIFACT_BYTES
        ):
            raise OSError("generated CAD artifact is outside its byte bound")
        while chunk := os.read(descriptor, 1024 * 1024):
            size += len(chunk)
            if size > MAX_GENERATED_CAD_ARTIFACT_BYTES:
                raise OSError("generated CAD artifact exceeds its byte bound")
            digest.update(chunk)
        after = os.fstat(descriptor)
        at_path = os.stat(path, follow_symlinks=False)
    finally:
        os.close(descriptor)
    if (
        not stat.S_ISREG(at_path.st_mode)
        or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        or (before.st_dev, before.st_ino, before.st_size)
        != (at_path.st_dev, at_path.st_ino, at_path.st_size)
        or size != before.st_size
    ):
        raise OSError("generated CAD artifact changed while it was hashed")
    return digest.hexdigest(), size


def _bounded_regular_file_bytes(
    path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
) -> bytes:
    """Freeze one already-verified export through a non-following descriptor."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None:
        raise OSError("generated CAD artifact platform lacks non-following opens")
    descriptor = os.open(path, flags | nofollow)
    chunks: list[bytes] = []
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != os.geteuid()
            or before.st_size != expected_size
            or not 0 < before.st_size <= MAX_GENERATED_CAD_ARTIFACT_BYTES
        ):
            raise OSError("generated CAD artifact identity is outside its bound")
        remaining = MAX_GENERATED_CAD_ARTIFACT_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        content = b"".join(chunks)
        after = os.fstat(descriptor)
        at_path = os.stat(path, follow_symlinks=False)
    finally:
        os.close(descriptor)
    before_identity = (
        before.st_dev,
        before.st_ino,
        before.st_mode,
        before.st_nlink,
        before.st_uid,
        before.st_size,
        before.st_mtime_ns,
        before.st_ctime_ns,
    )
    if (
        before_identity
        != (
            after.st_dev,
            after.st_ino,
            after.st_mode,
            after.st_nlink,
            after.st_uid,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        )
        or before_identity
        != (
            at_path.st_dev,
            at_path.st_ino,
            at_path.st_mode,
            at_path.st_nlink,
            at_path.st_uid,
            at_path.st_size,
            at_path.st_mtime_ns,
            at_path.st_ctime_ns,
        )
        or len(content) != expected_size
        or hashlib.sha256(content).hexdigest() != expected_sha256
    ):
        raise OSError("generated CAD artifact changed before publication")
    return content


_STEP_FILE_NAME_TIMESTAMP = re.compile(
    rb"(FILE_NAME\s*\(\s*'(?:[^']|'')*'\s*,\s*)"
    rb"'(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})'(?=\s*,)"
)
_STEP_REPRODUCIBILITY_TIMESTAMP = b"0000-00-00T00:00:00"


def _step_reproducibility_bytes(
    path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
) -> bytes:
    """Return STEP bytes with only one known OpenCascade timestamp masked."""

    content = _bounded_regular_file_bytes(
        path,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
    )
    data_offset = content.find(b"DATA;")
    header = content if data_offset < 0 else content[:data_offset]
    matches = tuple(_STEP_FILE_NAME_TIMESTAMP.finditer(header))
    if len(matches) != 1:
        return content
    timestamp_start, timestamp_end = matches[0].span("timestamp")
    return content[:timestamp_start] + _STEP_REPRODUCIBILITY_TIMESTAMP + content[timestamp_end:]


def _step_reproducibility_sha256(
    path: Path,
    *,
    expected_sha256: str,
    expected_size: int,
) -> str:
    """Hash STEP bytes while masking only OpenCascade's header timestamp.

    ISO-10303-21 ``FILE_NAME`` also carries author, organization, preprocessor,
    originating-system, and authorization fields. Those remain byte-strict:
    only the known wall-clock timestamp emitted as the second argument is
    volatile across clean rebuilds. Unknown or malformed headers fall back to
    the raw artifact hash rather than broadening normalization.
    """

    return hashlib.sha256(
        _step_reproducibility_bytes(
            path,
            expected_sha256=expected_sha256,
            expected_size=expected_size,
        )
    ).hexdigest()


def _workspace_artifact_id(kind: str, digest: str) -> str:
    if kind not in {
        "plugin-manifest",
        "project-runtime",
        "source",
        "step",
        "stl",
        "verification",
    } or not _SHA256.fullmatch(digest):
        raise GeneratedCadExecutionError("generated workspace artifact binding is invalid")
    return f"artifact-{kind}-{digest[:24]}"


def _workspace_module_source_artifact_id(path: str, digest: str) -> str:
    if _GENERATED_PROJECT_MODULE_PATH.fullmatch(path) is None or _SHA256.fullmatch(digest) is None:
        raise GeneratedCadExecutionError("generated workspace module source binding is invalid")
    binding = hashlib.sha256(_canonical({"path": path, "sha256": digest})).hexdigest()
    return f"artifact-source-module-{binding[:24]}"


def _workspace_module_artifact_id(
    kind: str,
    module_id: str,
    digest: str,
) -> str:
    if (
        kind not in {"step", "stl"}
        or _GENERATED_PROJECT_MODULE_PATH.fullmatch(f"source/parts/{module_id}.py") is None
        or _SHA256.fullmatch(digest) is None
    ):
        raise GeneratedCadExecutionError("generated workspace module artifact binding is invalid")
    binding = hashlib.sha256(
        _canonical(
            {
                "kind": kind,
                "module_id": module_id,
                "sha256": digest,
            }
        )
    ).hexdigest()
    return f"artifact-{kind}-module-{binding[:24]}"


def _generated_project_runtime_mapping(
    runtime: GeneratedProjectRuntimeResult,
) -> dict[str, object]:
    identity = runtime.execution_identity
    return {
        "executed_modules": list(runtime.executed_modules),
        "execution_identity": {
            "plugin_hash": identity.plugin_hash,
            "policy_hash": identity.policy_hash,
            "prompt_hash": identity.prompt_hash,
            "tool_hash": identity.tool_hash,
        },
        "graph_hash": runtime.graph.graph_hash,
        "manifest_sha256": runtime.manifest_sha256,
        "modules": [
            {
                "build": module.build.to_mapping(),
                "cache_key": module.cache_key,
                "containment_backend": module.build.containment_backend,
                "graph_binding_sha256": module.graph_binding_sha256,
                "module_id": module.module_id,
                "module_sha256": module.module_sha256,
                "path": module.path,
                "receipt_sha256": module.receipt_sha256,
                "reused": module.reused,
                "source_sha256": module.source_sha256,
                "step": {
                    "logical_key": module.build.step_logical_key,
                    "sha256": module.build.step_digest,
                    "size_bytes": module.build.step_size,
                },
                "stl": {
                    "logical_key": module.build.stl_logical_key,
                    "sha256": module.build.stl_digest,
                    "size_bytes": module.build.stl_size,
                },
            }
            for module in runtime.modules
        ],
        "obligations": [
            {
                "blocked_by": list(obligation.blocked_by),
                "details": dict(obligation.details),
                "kind": obligation.kind.value,
                "module_bindings": [list(binding) for binding in obligation.module_bindings],
                "module_ids": list(obligation.module_ids),
                "obligation_id": obligation.obligation_id,
                "verification_status": obligation.verification_status.value,
            }
            for obligation in runtime.obligations
        ],
        "project_id": runtime.project_id,
        "reused_modules": list(runtime.reused_modules),
        "root_hash": runtime.graph.root_hash,
    }


@dataclass(frozen=True, slots=True)
class _ToolPluginBinding:
    plugin_id: str
    plugin_hash: str
    version: str
    sdk_version: str
    manifest_artifact_id: str
    manifest_artifact_hash: str
    run_id: str

    def checkpoint_registration(self) -> Mapping[str, object]:
        return {
            "plugin_id": self.plugin_id,
            "content_hash": self.manifest_artifact_hash,
            "scope": "workspace",
            "version": self.version,
            "sdk_version": self.sdk_version,
        }


def _workspace_artifact_hashes(
    candidate: _PreparedGeneratedCad,
) -> dict[str, str]:
    source_files = dict(candidate.source_files)
    if source_files.get(candidate.source_path) != candidate.source_bytes:
        raise GeneratedCadExecutionError(
            "generated candidate entry source is not bound to its source map"
        )
    source_hashes = {
        path: hashlib.sha256(content).hexdigest() for path, content in sorted(source_files.items())
    }
    if source_hashes.get(candidate.source_path) != candidate.source_sha256:
        raise GeneratedCadExecutionError("generated candidate source-map hash binding is invalid")
    hashes = {
        _workspace_artifact_id("step", candidate.hashes["step"]): (candidate.hashes["step"]),
        _workspace_artifact_id("stl", candidate.hashes["stl"]): (candidate.hashes["stl"]),
    }
    for path, digest in source_hashes.items():
        artifact_id = (
            _workspace_artifact_id("source", digest)
            if len(source_files) == 1 and path == candidate.source_path
            else _workspace_module_source_artifact_id(path, digest)
        )
        hashes[artifact_id] = digest
    if candidate.project_runtime is not None:
        for module in candidate.project_runtime.modules:
            hashes[
                _workspace_module_artifact_id(
                    "step",
                    module.module_id,
                    module.build.step_digest,
                )
            ] = module.build.step_digest
            hashes[
                _workspace_module_artifact_id(
                    "stl",
                    module.module_id,
                    module.build.stl_digest,
                )
            ] = module.build.stl_digest
        runtime_bytes = _canonical(_generated_project_runtime_mapping(candidate.project_runtime))
        runtime_digest = hashlib.sha256(runtime_bytes).hexdigest()
        hashes[_workspace_artifact_id("project-runtime", runtime_digest)] = runtime_digest
    if candidate.plugin_binding is not None:
        hashes[candidate.plugin_binding.manifest_artifact_id] = (
            candidate.plugin_binding.manifest_artifact_hash
        )
    return hashes


@dataclass(frozen=True, slots=True)
class GeneratedCadRequest:
    """Strict persisted input for one governed generated-engineering tool call."""

    brief: str
    overall_size_mm: tuple[float, float, float] | None
    tolerance_mm: float | None
    request_sha256: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.brief, str)
            or not self.brief.strip()
            or "\x00" in self.brief
            or len(self.brief) > MAX_GENERATED_CAD_BRIEF_CHARS
        ):
            raise GeneratedCadRequestError(
                "generated-CAD brief must be bounded non-empty NUL-free text"
            )
        if self.overall_size_mm is None:
            # No stated envelope: the part is verified structurally only, so no
            # bounding-box tolerance may accompany it.
            if self.tolerance_mm is not None:
                raise GeneratedCadRequestError(
                    "tolerance_mm must be absent without an overall envelope"
                )
        else:
            if len(self.overall_size_mm) != 3:
                raise GeneratedCadRequestError("overall_size_mm must contain three axes")
            normalized_size: list[float] = []
            for value in self.overall_size_mm:
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                    or not 0.0 < float(value) <= MAX_GENERATED_CAD_DIMENSION_MM
                ):
                    raise GeneratedCadRequestError("overall_size_mm is outside its bounds")
                normalized_size.append(float(value))
            object.__setattr__(self, "overall_size_mm", tuple(normalized_size))
            if (
                isinstance(self.tolerance_mm, bool)
                or not isinstance(self.tolerance_mm, (int, float))
                or not math.isfinite(float(self.tolerance_mm))
                or not 0.0 < float(self.tolerance_mm) <= 10.0
            ):
                raise GeneratedCadRequestError("tolerance_mm is outside its bounds")
            object.__setattr__(self, "tolerance_mm", float(self.tolerance_mm))
        if not isinstance(self.request_sha256, str) or not _SHA256.fullmatch(self.request_sha256):
            raise GeneratedCadRequestError("request_sha256 must be a full SHA-256 digest")
        expected = _request_sha256(
            brief=self.brief,
            overall_size_mm=self.overall_size_mm,
            tolerance_mm=self.tolerance_mm,
        )
        if self.request_sha256 != expected:
            raise GeneratedCadRequestError("generated-CAD request hash is stale")

    @classmethod
    def from_text(cls, text: str) -> GeneratedCadRequest:
        if not isinstance(text, str) or not text.strip():
            raise GeneratedCadRequestError("generated engineering code requires a non-empty brief")
        brief = (
            _PREFIX.sub("", text, count=1).strip()
            if is_generated_cad_opt_in(text)
            else text.strip()
        )
        if not brief:
            raise GeneratedCadRequestError("generated-CAD brief is empty")
        try:
            requirements = derive_artifact_verification_requirements(brief)
            expected = requirements.required_checks[0].expected
            size = expected["size_mm"]
            overall_size_mm: tuple[float, float, float] | None = (
                float(size[0]),
                float(size[1]),
                float(size[2]),
            )
            tolerance_mm: float | None = GENERATED_CAD_TOLERANCE_MM
        except (VerificationContractError, KeyError, IndexError, TypeError, ValueError):
            # No unambiguous overall envelope was stated. Accept the free-form
            # brief and verify the part structurally only; do not derive or
            # invent an envelope from the text.
            overall_size_mm = None
            tolerance_mm = None
        request_hash = _request_sha256(
            brief=brief,
            overall_size_mm=overall_size_mm,
            tolerance_mm=tolerance_mm,
        )
        return cls(
            brief=brief,
            overall_size_mm=overall_size_mm,
            tolerance_mm=tolerance_mm,
            request_sha256=request_hash,
        )

    @classmethod
    def from_payload(cls, value: Mapping[str, Any]) -> GeneratedCadRequest:
        if not isinstance(value, Mapping):
            raise GeneratedCadRequestError("generated-CAD tool input has an invalid schema")
        keys = set(value)
        # An envelope is optional: a payload carries either the full envelope
        # schema (``overall_size_mm``/``tolerance_mm`` may be ``None`` for a
        # structurally-only part) or omits both envelope fields entirely. Old
        # payloads that always carried a concrete envelope still validate here.
        full_schema = {
            "brief",
            "contract_version",
            "overall_size_mm",
            "request_sha256",
            "tolerance_mm",
        }
        minimal_schema = {"brief", "contract_version", "request_sha256"}
        if keys != full_schema and keys != minimal_schema:
            raise GeneratedCadRequestError("generated-CAD tool input has an invalid schema")
        if value.get("contract_version") != GENERATED_CAD_CONTRACT_VERSION:
            raise GeneratedCadRequestError("generated-CAD tool contract is unsupported")
        raw_size = value.get("overall_size_mm")
        if raw_size is None:
            overall_size_mm: tuple[Any, ...] | None = None
        elif not isinstance(raw_size, (list, tuple)) or len(raw_size) != 3:
            raise GeneratedCadRequestError("overall_size_mm must contain three axes")
        else:
            overall_size_mm = tuple(raw_size)
        return cls(
            brief=value.get("brief"),
            overall_size_mm=overall_size_mm,
            tolerance_mm=value.get("tolerance_mm"),
            request_sha256=value.get("request_sha256"),
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "brief": self.brief,
            "contract_version": GENERATED_CAD_CONTRACT_VERSION,
            "overall_size_mm": (
                list(self.overall_size_mm) if self.overall_size_mm is not None else None
            ),
            "request_sha256": self.request_sha256,
            "tolerance_mm": self.tolerance_mm,
        }

    def to_part_brief(
        self, *, output_root: Path, internal_features: Sequence[Mapping[str, Any]] = ()
    ) -> PartBrief:
        """Build the author's brief.

        `internal_features` carries the values the part will be MEASURED against, from
        the same structured provenance the verifier reads. Default empty because two of
        the four callers want only `parameters` and have no provenance in scope.
        """

        if self.overall_size_mm is None:
            # No stated envelope: build a brief with no bounding-box assertion.
            # The generation loop still enforces watertightness, valid solids,
            # and positive volume. Process-specific rules run only when the brief
            # states a process unambiguously.
            return PartBrief(
                brief_id=f"generated-{self.request_sha256[:20]}",
                title="Generated engineering CAD part",
                category="generated_cad",
                description=self.brief,
                parameters={},
                assertions=(),
                allow_no_assertions=True,
                internal_features=tuple(internal_features),
                **_manufacturing_process_fields(self.brief),
                output_root=output_root,
            )
        x_mm, y_mm, z_mm = self.overall_size_mm
        return PartBrief(
            brief_id=f"generated-{self.request_sha256[:20]}",
            title="Generated engineering CAD part",
            category="generated_cad",
            description=self.brief,
            parameters={
                "overall_x_mm": x_mm,
                "overall_y_mm": y_mm,
                "overall_z_mm": z_mm,
            },
            **_manufacturing_process_fields(self.brief),
            assertions=tuple(
                DimensionalAssertion(
                    fact=f"bbox_size_{axis}_mm",
                    operator="within",
                    expected=expected,
                    tolerance=self.tolerance_mm,
                )
                for axis, expected in zip("xyz", self.overall_size_mm, strict=True)
            ),
            internal_features=tuple(internal_features),
            output_root=output_root,
        )

    def to_project_entry_brief(self, *, output_root: Path) -> PartBrief:
        """Build the designated entry module without misapplying assembly dimensions."""

        return PartBrief(
            brief_id=f"generated-entry-{self.request_sha256[:20]}",
            title="Generated engineering project entry part",
            category="generated_cad",
            description=self.brief,
            parameters={},
            assertions=(),
            allow_no_assertions=True,
            **_manufacturing_process_fields(self.brief),
            output_root=output_root,
        )


@dataclass(frozen=True, slots=True)
class GeneratedCadPartJob:
    """One independently isolated part pipeline in a bounded parallel batch.

    ``generation`` is deliberately explicit and is forwarded unchanged on every
    attempt. The batch coordinator never derives it from an attempt number or
    completion order, so a repair reopens the same per-part workspace.
    """

    part_id: str
    payload: Mapping[str, Any]
    generation: str
    execution_id: str
    prior_failure: str = ""

    def __post_init__(self) -> None:
        if (
            not isinstance(self.part_id, str)
            or not self.part_id
            or "\x00" in self.part_id
            or len(self.part_id) > 128
        ):
            raise GeneratedCadRequestError("generated-CAD part id is invalid")
        if not isinstance(self.payload, Mapping):
            raise GeneratedCadRequestError("generated-CAD part payload must be an object")
        if (
            not isinstance(self.generation, str)
            or not self.generation
            or "\x00" in self.generation
            or len(self.generation) > 256
        ):
            raise GeneratedCadRequestError("generated-CAD part generation id is invalid")
        if (
            not isinstance(self.execution_id, str)
            or not self.execution_id
            or "\x00" in self.execution_id
            or len(self.execution_id) > 256
        ):
            raise GeneratedCadRequestError("generated-CAD part execution id is invalid")
        if (
            not isinstance(self.prior_failure, str)
            or "\x00" in self.prior_failure
            or len(self.prior_failure) > MAX_GENERATED_CAD_FAILURE_CHARS
        ):
            raise GeneratedCadRequestError("generated-CAD part repair feedback is invalid")


def _validate_generated_project_source_files(
    files: Mapping[str, bytes],
) -> None:
    """Validate the bounded, independent module map before retaining it."""

    paths = tuple(sorted(files))
    if not _GENERATED_PROJECT_MIN_MODULES <= len(paths) <= (_GENERATED_PROJECT_MAX_MODULES):
        raise AuthoringProtocolError("generated-CAD project authoring requires 2 to 32 modules")
    if GENERATED_ENGINEERING_SOURCE_PATH not in files:
        raise AuthoringProtocolError(
            "generated-CAD project authoring requires the designated entry module"
        )

    folded_paths: set[str] = set()
    module_ids: set[str] = set()
    parsed_modules: list[tuple[str, ast.Module]] = []
    for path in paths:
        folded_path = path.casefold()
        if folded_path in folded_paths:
            raise AuthoringProtocolError(
                "generated-CAD project contains case-colliding module paths"
            )
        folded_paths.add(folded_path)
        match = _GENERATED_PROJECT_MODULE_PATH.fullmatch(path)
        if match is None:
            raise AuthoringProtocolError(
                "generated-CAD project modules must use exact paths matching "
                f"{_GENERATED_PROJECT_MODULE_PATH_PATTERN}"
            )
        module_id = match.group("module_id")
        module_ids.add(module_id)
        try:
            source = files[path].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AuthoringProtocolError(
                f"generated-CAD project module is not UTF-8: {path}"
            ) from exc
        try:
            tree = ast.parse(source, filename=path)
        except SyntaxError as exc:
            raise AuthoringProtocolError(
                f"generated-CAD project module is not valid Python: {path}"
            ) from exc
        parsed_modules.append((module_id, tree))

    for module_id, tree in parsed_modules:
        for node in ast.walk(tree):
            imported_names: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                imported_names = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    raise AuthoringProtocolError(
                        f"generated-CAD project module {module_id!r} cannot use relative imports"
                    )
                imported_names = (node.module or "",)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "__import__"
            ):
                raise AuthoringProtocolError(
                    f"generated-CAD project module {module_id!r} cannot use dynamic imports"
                )
            for imported_name in imported_names:
                root = imported_name.split(".", 1)[0]
                if root == "importlib":
                    raise AuthoringProtocolError(
                        f"generated-CAD project module {module_id!r} cannot use dynamic imports"
                    )
                if (
                    root in module_ids
                    or imported_name == "parts"
                    or imported_name.startswith("parts.")
                    or imported_name == "source"
                    or imported_name.startswith("source.")
                ):
                    raise AuthoringProtocolError(
                        f"generated-CAD project module {module_id!r} cannot import "
                        "another generated module"
                    )


HOST_DESIGN_CONTEXT_CONTRACT_VERSION = "lattice.host-design-context/1"


def unrestricted_routing() -> bool:
    """Whether a routing refusal may fall through to raw authoring.

    Owner directive 2026-08-06: run unrestricted. Most refusals in this pipeline happen
    AFTER the solid is built -- the part is authored, measured, its geometry kept, and only
    publication is refused. Recipe selection is the exception: it raises before any
    authoring, so the part is never written and leaves nothing behind. Measured across three
    V8 runs, 19 parts were lost that way and produced no solid at all.

    So this is the only gate whose removal changes what gets BUILT.

    Raw authoring is a real route, not a bypass. The source is still written under the
    untrusted policy, still executed in OS containment, still measured by the kernel, and
    still faces the publication gate. Nothing is marked proven that was not proven.

    Default off: a production run should still be told that its recipe library could not
    cover a brief.
    """

    return os.environ.get("LATTICE_UNRESTRICTED_ROUTING", "").strip() == "1"


# The wall the contained kernel gets, and the second of only two limits in this pipeline
# that stop a part EXISTING. Measured 2026-08-06, run 20:
#
#     contained CAD execution failed (timeout/WallTimeout): containment wall limit exceeded
#     (witnessed: parent deadline); configured_wall_seconds=120.0;
#     observed_wall_seconds=120.02118170820177
#
# 120 seconds was sized when parts were boxes with holes. The same run measured a flywheel at
# 317 faces, 306 of them planar -- a ring gear -- which is a different amount of kernel work,
# and it took 539s end to end. Rich geometry is the point of an unrestricted run, and this
# cap refuses exactly the parts that prove it works.
#
# Unlike almost every other refusal here, a wall timeout leaves NOTHING: the kernel is killed
# mid-build, so there is no solid, no measurement and nothing retained.
#
# STILL FINITE. An unbounded contained execution is a hung run, not an unrestricted one, and
# this deadline is what stops a runaway script holding a core forever.
_GOVERNED_CONTAINED_WALL_SECONDS = 120
# 600, NOT MORE, because `cad_runner.runner.MAX_GENERATED_TIMEOUT_S` is 600 and the
# containment layer rejects anything above it:
#
#     policy_error/InvalidConfig: timeout_s must be an integer from 1 to 600
#
# I set this to 900 in 874268211 without reading that ceiling, and the first run under it
# lost four parts to the error above -- a limit I raised to stop parts dying killed parts.
# The ceiling is the contract; this is the largest value inside it, five times the governed
# 120.
_UNRESTRICTED_CONTAINED_WALL_SECONDS = MAX_GENERATED_TIMEOUT_S


def contained_wall_seconds() -> int:
    """Seconds of kernel wall clock one contained CAD execution may use."""

    if unrestricted_routing():
        return _UNRESTRICTED_CONTAINED_WALL_SECONDS
    return _GOVERNED_CONTAINED_WALL_SECONDS





def publication_adapters_missing(executor: Any) -> tuple[str, ...]:
    """Which of the three publication adapters are absent, named individually.

    A generated-CAD part cannot be authored at all without these. Measured 2026-08-06: a
    416-piece V8 run with `--no-vision` reported "0/416 parts PUBLISHED, 0/416 geometry
    verified, $0.0000" with zero STEP files and zero authored source on disk, because the
    check below raises before any part is built. Twenty minutes to establish nothing.

    Exported so the decision can be taken where the configuration is CHOSEN, at the cost of
    one message, instead of where it fails, at the cost of the whole run. One list, read by
    both, so a run cannot pass a pre-flight and then fail at publication anyway.

    Names each one. "adapters absent" is not a reason; "vision" is.
    """

    absent: list[str] = []
    if getattr(executor, "verification_capture", None) is None:
        absent.append("a canonical render adapter")
    if getattr(executor, "verification_inspector", None) is None:
        absent.append("a vision adapter")
    if getattr(executor, "verification_measurements", None) is None:
        absent.append("a measurement adapter")
    return tuple(absent)




def _selection_failure_message(decision: Any) -> str:
    """The one line a reader gets when recipe selection gives up.

    `invalid_selection_output` is raised from ONE except clause catching six different
    failures -- recipe discovery, UTF-8 decode, JSON parse, a duplicate JSON key, a
    non-object top level, and a schema violation. `recipe_library.selection` added
    `SelectionDecision.diagnostic` to say which, carrying the exception type and, for a
    schema violation, the failing field paths.

    This message never read it. Measured 2026-08-06: two consecutive V8 runs lost parts to
    the undiagnosable form of this string, 16 of the first 25 and 13 of the first 28, while
    the field that names the cause sat populated one attribute away.

    BOUNDED AND FLATTENED because it lands in a log line and an exception message. The
    diagnostic is built to `calllog.py`'s rule -- exception types and field paths, never
    prompt or output bodies -- so nothing here is content; the bound is against a long
    field path turning one part's failure into a wall.
    """

    base = (
        f"{decision.reason_code}; recipe_id={decision.recipe_id or 'none'}; "
        f"missing_keys={','.join(decision.missing_keys) or 'none'}"
    )
    raw = getattr(decision, "diagnostic", None)
    if not isinstance(raw, str) or not raw.strip():
        return base
    flattened = " ".join(raw.replace("\x00", "").split())
    return f"{base}; cause={flattened[:300]}"




def _briefed_internal_features(
    material_provenance: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    """The internal features to hand the RECIPE author, read from the same provenance.

    `_host_design_context` below has read these all along, "in the author's own terms" by
    its own docstring, and its only caller was the model-authored PROJECT path. The recipe
    path -- the one that authored all 30 designs of the 311-piece V8 of 2026-08-06 -- built
    its prompt without them. Its cylinder block was briefed "hollow block, 450 x 420 x 380
    mm" and measured against eight 96 mm bores that appear nowhere in its prompt: searched
    verbatim, `hole_count` ABSENT and `largest_hole_diameter` ABSENT.

    Deliberately reads the SAME function rather than the provenance directly. A second
    reader of one fact is how these two drift, and this repository has found that bug nine
    times.
    """

    context = _host_design_context(material_provenance)
    if not context:
        return ()
    features = context.get("internal_features")
    if not isinstance(features, Sequence) or isinstance(features, (str, bytes)):
        return ()
    return tuple(item for item in features if isinstance(item, Mapping))


def _host_design_context(
    material_provenance: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """The internal dimensions the author must build, in the author's own terms.

    Reads the SAME structured provenance the verifier reads, so the two cannot drift
    -- this is deliberately not a second copy of the feature list. `None` when the
    allocation carries nothing internal, so a part with only an envelope sees no extra
    input at all.

    Only fields the author needs to BUILD are exposed. Basis and derivation stay out:
    they are provenance for the record, and telling the author a value was "assumed"
    invites it to substitute its own.
    """

    # Imported here rather than at module scope, matching every other use in this
    # file: design-planner is a runtime dependency and the top-level import order
    # already avoids it.
    from design_planner.typed_requirements import MEASUREMENTS_BY_NAME

    def entries(key: str) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        for record in material_provenance:
            if not isinstance(record, Mapping):
                continue
            raw = record.get(key) or ()
            if isinstance(raw, (str, bytes, bytearray)) or not isinstance(raw, Sequence):
                continue
            for item in raw:
                if not isinstance(item, Mapping):
                    continue
                measurement = MEASUREMENTS_BY_NAME.get(str(item.get("measurement") or ""))
                value = item.get("value")
                if measurement is None or isinstance(value, bool):
                    continue
                if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                    continue
                collected.append(
                    {
                        "comparison": str(item.get("comparison") or "equals"),
                        "measurement": measurement.name,
                        "name": str(item.get("name") or "").strip(),
                        "unit": measurement.unit,
                        "value": float(value),
                    }
                )
        return collected

    features = entries("features")
    constraints = entries("host_constraints")
    if not features and not constraints:
        return None
    return {
        "contract_version": HOST_DESIGN_CONTEXT_CONTRACT_VERSION,
        "instruction": (
            # The old text promised "Each is measured on the final solid by the
            # named measurement and compared against its value." That became FALSE
            # when an assumed feature stopped raising a mandatory requirement: it is
            # still listed here and no longer compared. An instruction that describes
            # a state which is not the state is worse than none.
            #
            # Deliberately still NOT saying which entries are enforced. The same
            # reasoning that keeps `basis` out of this payload applies -- telling the
            # author a feature is unchecked invites it to skip the feature, and the
            # host wants it built either way.
            "Mandatory host-owned design input. Build every internal feature listed "
            "here and satisfy every manufacturing constraint. Each names the "
            "measurement the host uses to check it. Do not restate these in prose; "
            "build them."
        ),
        "internal_features": features,
        "manufacturing_constraints": constraints,
    }


class _CapturedAuthoringModel:
    """Per-execution Cerebras adapter with exact, bounded usage capture."""

    @property
    def model_id(self) -> str:
        return authoring_model_id()

    exact_source_output = True
    governed_generated_authoring_version = 1

    def __init__(
        self,
        router: Any,
        *,
        cancelled: Any,
        deadline: float,
        max_tokens: int,
        prompt_registry: PromptRegistry,
        prompt_kind: PromptKind = PromptKind.INITIAL_IMPLEMENTATION,
        source_files: Mapping[str, bytes | str] | None = None,
        requirement_ids: tuple[str, ...],
        overall_size_mm: tuple[float, float, float] | None = None,
        tolerance_mm: float | None = None,
        source_path: str = GENERATED_ENGINEERING_SOURCE_PATH,
        target_intent: PatchIntent | str | None = None,
        project_mode: bool = False,
        reserve_model_call: Callable[[PromptKind, int], str] | None = None,
        reconcile_model_call: Callable[[str, int | None], None] | None = None,
        design_context: Mapping[str, Any] | None = None,
    ) -> None:
        if getattr(router, "bounded_call_version", None) != 1 or not callable(
            getattr(router, "call_with_usage_bounded", None)
        ):
            raise TypeError("generated-CAD router must expose bounded model completion v1")
        if not math.isfinite(deadline):
            raise ValueError("generated-CAD model deadline must be finite")
        if (
            isinstance(max_tokens, bool)
            or not isinstance(max_tokens, int)
            or not 1 <= max_tokens <= GENERATED_CAD_MAX_COMPLETION_TOKENS
        ):
            raise ValueError("generated-CAD model token cap is invalid")
        if not isinstance(prompt_registry, PromptRegistry):
            raise TypeError("generated-CAD authoring requires a verified PromptRegistry")
        try:
            prompt_kind = PromptKind(prompt_kind)
        except (TypeError, ValueError) as exc:
            raise TypeError("generated-CAD authoring prompt kind is invalid") from exc
        if not isinstance(project_mode, bool):
            raise TypeError("generated-CAD project mode must be boolean")
        self._router = router
        self._cancelled = cancelled
        self._deadline = deadline
        self._max_tokens = min(max_tokens, GENERATED_CAD_MAX_COMPLETION_TOKENS)
        self._attempt = 0
        # Construction guidance is per-PART, so it is computed once and reused across
        # repair attempts: the geometry does not change between them. None means "not
        # yet asked"; "" means asked and unavailable, which must not be retried.
        self._cached_hint: str | None = None
        self._usage: list[ModelUsage] = []
        self._call_ids: list[str] = []
        self._usage_tainted = False
        self._prompt_registry = prompt_registry
        self._prompt_kind = prompt_kind
        # DESIGN INTENT THE AUTHOR MUST SEE, AND THE CLAIM SOURCE MUST NOT CARRY.
        #
        # Allocated features became mandatory RequirementRecords with measurement
        # thresholds, and the author was never told about any of them: `host_input`
        # carried only `host_generation_prompt` and `overall_envelope_constraint`, and
        # `preserve_requirements` carries requirement IDs, not their content. The host
        # required a bore it never asked for. Measured on a real gearbox run, four
        # gears received bores of 20, 20, 28 and 100 mm against shafts of 20, 25 and
        # 30 mm, one of them computing its bore from the gear's own face width because
        # that was the only number the brief contained.
        #
        # This travels on the AUTHORING channel, never in `host_generation_prompt`.
        # That string is the claim source: every clause in it becomes a mandatory
        # requirement, so restating a feature there would create a second claim free to
        # drift from the measurement identity that already proves it. The invariant is
        # machine-checked -- `_requirement_set_sha256` must not move when this is
        # populated, which is the formal statement of "the requirement set must not
        # change when the authoring prompt gets richer".
        if design_context is not None and not isinstance(design_context, Mapping):
            raise TypeError("generated-CAD design context must be a mapping")
        self._design_context = dict(design_context) if design_context else None
        if (
            not isinstance(requirement_ids, tuple)
            or not requirement_ids
            or len(requirement_ids) > 64
            or len(set(requirement_ids)) != len(requirement_ids)
            or any(not isinstance(item, str) or not item for item in requirement_ids)
        ):
            raise TypeError("generated-CAD canonical requirement IDs are invalid")
        self._requirement_ids = requirement_ids
        if overall_size_mm is None:
            if tolerance_mm is not None:
                raise TypeError(
                    "generated-CAD authoring tolerance requires an overall envelope"
                )
            self._overall_size_mm = None
            self._tolerance_mm = None
        else:
            if not isinstance(overall_size_mm, tuple) or len(overall_size_mm) != 3:
                raise TypeError(
                    "generated-CAD authoring overall envelope must contain three axes"
                )
            normalized_size: list[float] = []
            for value in overall_size_mm:
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                    or not 0.0 < float(value) <= MAX_GENERATED_CAD_DIMENSION_MM
                ):
                    raise TypeError("generated-CAD authoring overall envelope is invalid")
                normalized_size.append(float(value))
            if (
                isinstance(tolerance_mm, bool)
                or not isinstance(tolerance_mm, (int, float))
                or not math.isfinite(float(tolerance_mm))
                or not 0.0 < float(tolerance_mm) <= 10.0
            ):
                raise TypeError("generated-CAD authoring envelope tolerance is invalid")
            self._overall_size_mm = (
                normalized_size[0],
                normalized_size[1],
                normalized_size[2],
            )
            self._tolerance_mm = float(tolerance_mm)
        if source_path not in {
            GENERATED_ENGINEERING_SOURCE_PATH,
            _GENERATED_PART_BUILDER_SOURCE_PATH,
        }:
            raise ValueError("generated-CAD authoring target is not host-approved")
        if target_intent is None:
            normalized_intent: PatchIntent | None = None
        else:
            try:
                normalized_intent = PatchIntent(target_intent)
            except (TypeError, ValueError) as exc:
                raise TypeError("generated-CAD authoring target intent is invalid") from exc
        if project_mode and normalized_intent is PatchIntent.PLUGIN:
            raise ValueError("generated-CAD project mode and plugin mode are mutually exclusive")
        if (
            source_path == _GENERATED_PART_BUILDER_SOURCE_PATH
            and normalized_intent is not PatchIntent.PLUGIN
        ) or (
            source_path == GENERATED_ENGINEERING_SOURCE_PATH
            and normalized_intent is PatchIntent.PLUGIN
        ):
            raise ValueError("generated-CAD plugin intent and path are inconsistent")
        if project_mode and source_path != GENERATED_ENGINEERING_SOURCE_PATH:
            raise ValueError("generated-CAD project mode requires the designated entry module")
        self._source_path = source_path
        self._target_intent = normalized_intent
        self._project_mode = project_mode
        self._allowed_edit_scope = (
            (_GENERATED_PROJECT_ALLOWED_SCOPE,) if project_mode else (self._source_path,)
        )
        if (reserve_model_call is None) != (reconcile_model_call is None):
            raise TypeError("generated-CAD repair reservation callbacks must be all-or-none")
        if reserve_model_call is not None and (
            not callable(reserve_model_call) or not callable(reconcile_model_call)
        ):
            raise TypeError("generated-CAD repair reservation callbacks are invalid")
        self._reserve_model_call = reserve_model_call
        self._reconcile_model_call = reconcile_model_call
        self._files = {
            str(path): (content.encode("utf-8") if isinstance(content, str) else bytes(content))
            for path, content in (source_files or {}).items()
        }
        # Validate the complete inherited source map before it can be included
        # in a prompt or become a patch base.
        file_map_hash(self._files)
        if self._project_mode and self._files:
            _validate_generated_project_source_files(self._files)
        elif set(self._files) - {self._source_path}:
            raise ValueError("generated-CAD compatibility runner supports one entry module")
        self._bundles: list[PatchBundle] = []
        self._bundle_prompt_kinds: list[PromptKind] = []

    @property
    def usage(self) -> tuple[ModelUsage, ...]:
        return tuple(self._usage)

    @property
    def usage_tainted(self) -> bool:
        return self._usage_tainted

    @property
    def call_ids(self) -> tuple[str, ...]:
        return tuple(self._call_ids)

    @property
    def source_files(self) -> Mapping[str, bytes]:
        return dict(self._files)

    @property
    def bundles(self) -> tuple[PatchBundle, ...]:
        return tuple(self._bundles)

    @property
    def applied_prompt_kind(self) -> PromptKind:
        if not self._bundle_prompt_kinds:
            raise RuntimeError("no governed PatchBundle has been applied")
        return self._bundle_prompt_kinds[-1]

    def _governed_prompt(
        self,
        generation_prompt: str,
        *,
        kind: PromptKind,
        protocol_failure: str,
    ) -> str:
        existing_source = {
            path: content.decode("utf-8") for path, content in sorted(self._files.items())
        }
        prompt_entry = self._prompt_registry.entry_for(kind)
        expected_intent = (
            self._target_intent.value
            if self._target_intent is not None
            else (PatchIntent.PATCH.value if self._files else PatchIntent.CREATE.value)
        )
        target_diagnostics = (
            ("DIAG-output-schema-violation",)
            if protocol_failure
            else (
                (_GENERATED_PART_BUILDER_DIAGNOSTIC,)
                if self._target_intent is PatchIntent.PLUGIN
                else ()
            )
        )
        patch_contract = {
            "allowed_edit_scope": list(self._allowed_edit_scope),
            "declared_tests": list(_GENERATED_DECLARED_TESTS),
            "expected_artifacts": list(_GENERATED_EXPECTED_ARTIFACTS),
            "expected_intent": expected_intent,
            "preserve_requirements": (
                list(self._requirement_ids)
                if self._files or self._target_intent is PatchIntent.PLUGIN
                else []
            ),
            "target_diagnostics": list(target_diagnostics),
        }
        overall_envelope_constraint = (
            {
                "axis_order": ["x", "y", "z"],
                "constraint_level": "hard",
                "instruction": (
                    "The final produced solid bounding box must satisfy every axis; "
                    "do not reinterpret, omit, or relax this overall envelope."
                ),
                "overall_size_mm": list(self._overall_size_mm),
                "tolerance_mm": self._tolerance_mm,
            }
            if self._overall_size_mm is not None
            else None
        )
        host_input = {
            "absent_content_hash": ABSENT_CONTENT_HASH,
            "allowed_edit_scope": list(self._allowed_edit_scope),
            "base_revision_hash": file_map_hash(self._files),
            "base_file_hashes": {
                path: content_hash(content) for path, content in sorted(self._files.items())
            },
            "existing_source": existing_source,
            "host_generation_prompt": generation_prompt,
            "model_route": {
                # Both resolved at CALL time. The provider was hardcoded "cerebras"
                # beside a resolved model id, so every Gemini-authored part recorded
                # the wrong provider in its own audit input -- a claim about which
                # service produced the geometry, wrong in the durable record.
                "model": authoring_model_id(),
                "provider": resolved_authoring_provider(),
            },
            "overall_envelope_constraint": overall_envelope_constraint,
            "patch_contract": patch_contract,
            "prompt": {
                "content_hash": prompt_entry.content_hash,
                "kind": prompt_entry.kind.value,
                "registry_reference": self._prompt_registry.reference,
                "semantic_version": prompt_entry.semantic_version,
            },
            "protocol_failure": protocol_failure or None,
            "required_entry_module": self._source_path,
        }
        if self._design_context is not None:
            host_input["host_design_context"] = self._design_context
        if self._project_mode:
            host_input["project_mode"] = True
            host_input["independent_module_contract"] = {
                "local_imports_allowed": False,
                "max_modules": _GENERATED_PROJECT_MAX_MODULES,
                "min_modules": _GENERATED_PROJECT_MIN_MODULES,
                "module_path_pattern": _GENERATED_PROJECT_MODULE_PATH_PATTERN,
                "required_entry_module": self._source_path,
            }
        return (
            self._prompt_registry.prompt_for(kind)
            + _HOST_INPUT_MARKER
            + json.dumps(
                host_input,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            )
        )

    def _authoring_role(self) -> str:
        """Which model authors THIS attempt.

        Measured 2026-07-31 on the cheap authoring model: 10/10 parts produced correct
        geometry and 7 of 10 were refused by VISION, three of them on `whole_artifact`
        -- "does this look like the thing at all". The parts were dimensionally right
        and visually wrong, which a bounding box cannot detect and a render can.

        A visual repair is exactly the case where the cheap model has already
        demonstrated it cannot see what it got wrong. Escalating only that attempt keeps
        the volume on the cheap model and spends the expensive one where it is the
        difference between a published part and a discarded one.

        Off by default: it changes which model a run bills, and that is not a default
        anyone should get without measuring it. `LATTICE_ESCALATE_VISUAL_REPAIR=1`.
        """

        if (
            self._prompt_kind is PromptKind.VISUAL
            and os.environ.get("LATTICE_ESCALATE_VISUAL_REPAIR", "0").strip()
            in {"1", "true", "yes"}
        ):
            # The planning tier: stronger, and already the model that reasons about
            # shape elsewhere in this pipeline.
            return "design_review"
        return "cad_authoring"

    def _construction_hint(self, prompt: str) -> str:
        """Ask the PLANNING model how to build this, for the AUTHORING model to read.

        The planning model is stronger and already reasons about the part; the authoring
        model is cheap and high-volume. Having the strong one write concrete build
        guidance for the weak one costs a few hundred tokens on a call that is already
        far cheaper than the authoring reservation.

        THIS IS GUIDANCE, NOT A REQUIREMENT, and the distinction is the whole reason it
        can exist. Brief text becomes requirements and visual features, so adding help
        THERE is punished -- measured 2026-07-30, putting derivations and part role in
        the brief made every part fail, because the arithmetic read as further claims to
        satisfy. This rides in the prompt the author reads and creates no obligation.

        Computed once per part and reused across repair attempts: the geometry does not
        change between them, so paying for it again would be waste.

        Fails OPEN to an empty string. A hint is help; a run must never fail because
        help was unavailable.
        """

        if self._cached_hint is not None:
            return self._cached_hint
        self._cached_hint = ""
        try:
            text, _in, _out = self._router.call_with_usage_bounded(
                "design_review",
                (
                    "You are briefing a smaller model that will write CadQuery code for "
                    "the part below. Give it at most 8 short lines of concrete "
                    "construction guidance: which primitive to start from, which "
                    "operations in which order, and the one mistake most likely to "
                    "produce a wrong or unmanufacturable solid here.\n\n"
                    "Do NOT restate the dimensions, do NOT add requirements, and do NOT "
                    "write code. Only how to build it.\n\nPART:\n" + prompt[:4000]
                ),
                attempt=0,
                # The planning role runs at thinking=high, and Gemini charges THINKING
                # against max_output_tokens. The hint itself is eight short lines; this
                # budget is for the reasoning in front of it.
                max_tokens=HIGH_THINKING_OUTPUT_TOKENS,
                # The SAME cancellation and deadline the authoring call uses. Omitting
                # them raised TypeError on every invocation, the hint failed open every
                # time, and the run looked healthy because failing open is what it is
                # supposed to do. Caught only by logging whether a hint was obtained --
                # "the part built fine" could never have revealed it.
                cancel=self._cancelled,
                deadline=self._deadline,
            )
        except Exception as exc:  # noqa: BLE001 - guidance must never fail a run
            _TYPED_PROOF_LOGGER.info("construction hint unavailable: %s", exc)
            return ""
        if isinstance(text, str) and text.strip():
            self._cached_hint = text.strip()[:4000]
        # Say whether a hint was actually obtained. Without this the only evidence is
        # the absence of an error, and "the part built fine" is not evidence the hint
        # fired -- it is evidence something else worked. Measured 2026-07-31: a hinted
        # part published correctly while the hint had almost certainly failed open.
        _TYPED_PROOF_LOGGER.info(
            "construction hint %s (%d chars)",
            "obtained" if self._cached_hint else "EMPTY",
            len(self._cached_hint),
        )
        return self._cached_hint

    def complete(
        self, prompt: str, max_tokens: int = GENERATED_CAD_DEFAULT_COMPLETION_TOKENS
    ) -> tuple[str, int, int]:
        hint = self._construction_hint(prompt) if _construction_hints_enabled() else ""
        if hint:
            prompt = (
                f"{prompt}\n\nCONSTRUCTION GUIDANCE (from the planning model; this is "
                f"advice on HOW to build it, not additional requirements):\n{hint}"
            )
        bounded_max_tokens = min(max_tokens, self._max_tokens)
        total_input_tokens = 0
        total_output_tokens = 0
        protocol_failure = ""
        for protocol_attempt in range(MAX_PATCH_PROTOCOL_ATTEMPTS):
            if len(self._usage) >= MAX_REPORT_SEQUENCE_ENTRIES:
                raise RuntimeError("generated-CAD model usage exceeds the report bound")
            kind = (
                self._prompt_kind
                if self._attempt == 0 and not protocol_failure
                else PromptKind.COMPILER_SOURCE_POLICY
            )
            governed_prompt = self._governed_prompt(
                prompt,
                kind=kind,
                protocol_failure=protocol_failure,
            )
            reservation_id = (
                self._reserve_model_call(kind, bounded_max_tokens)
                if self._reserve_model_call is not None
                else None
            )
            settled_tokens: int | None = None
            try:
                text, input_tokens, output_tokens = self._router.call_with_usage_bounded(
                    self._authoring_role(),
                    governed_prompt,
                    attempt=self._attempt,
                    max_tokens=bounded_max_tokens,
                    cancel=self._cancelled,
                    deadline=self._deadline,
                )
                self._attempt += 1
                # Verification's public parser revalidates these fields too;
                # reject malformed fakes here so costs cannot be invented.
                if (
                    not isinstance(text, str)
                    or isinstance(input_tokens, bool)
                    or not isinstance(input_tokens, int)
                    or input_tokens < 0
                    or isinstance(output_tokens, bool)
                    or not isinstance(output_tokens, int)
                    or output_tokens < 0
                ):
                    raise RuntimeError("generated-CAD authoring returned invalid model usage")
                # The provider's exact usage is now proven.  Every failure below
                # this point is a host-side judgement about a call whose cost is
                # known, not uncertainty about whether the reservation was
                # consumed, so it must not be recorded as an uncertain call.
                settled_tokens = input_tokens + output_tokens
                models = getattr(self._router, "models", {})
                selected = models.get("authoring") if isinstance(models, Mapping) else None
                expected_model_id = authoring_model_id()
                model_id = str(getattr(selected, "model_id", expected_model_id))
                # The guard's purpose is that the model which ACTUALLY answered is
                # the one the router was configured to use, so a substituted or
                # mock model cannot be billed and recorded as authoring. It must
                # therefore compare against the CONFIGURED id resolved at call
                # time, not a constant captured at import: the import-time
                # constant made every run fail the moment the configured
                # authoring model changed, which is a false negative rather than
                # the substitution it exists to catch.
                if model_id != expected_model_id:
                    raise RuntimeError(
                        "generated-CAD authoring selected an unexpected model: "
                        f"configured {expected_model_id!r}, answered {model_id!r}"
                    )
                provider, input_rate, output_rate = authoring_usage_rates(model_id)
                usage = ModelUsage(
                    provider=provider,
                    model_id=model_id,
                    purpose="generated_cad_authoring",
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    input_usd_per_mtok=input_rate,
                    output_usd_per_mtok=output_rate,
                )
                audit = getattr(self._router, "audit", None)
                succeeded_call_id = getattr(audit, "succeeded_call_id", None)
                if callable(succeeded_call_id):
                    call_id = succeeded_call_id(
                        task="cad_authoring",
                        prompt=governed_prompt,
                        output=text,
                    )
                    if isinstance(call_id, str) and call_id:
                        self._call_ids.append(call_id)
            except Exception:
                # Before exact usage is proven, an exception can mean the durable
                # reservation was consumed without exact provider usage.
                # Preserve that uncertainty across any later retry.  Once
                # settled_tokens is bound the provider's cost is known exactly,
                # so settle it truthfully instead of poisoning the whole turn.
                if settled_tokens is None:
                    self._usage_tainted = True
                if reservation_id is not None and self._reconcile_model_call is not None:
                    self._reconcile_model_call(reservation_id, settled_tokens)
                raise
            self._usage.append(usage)
            if reservation_id is not None and self._reconcile_model_call is not None:
                self._reconcile_model_call(
                    reservation_id,
                    input_tokens + output_tokens,
                )
            total_input_tokens += input_tokens
            total_output_tokens += output_tokens
            try:
                bundle = PatchBundle.from_model_json(text)
                expected_intent = (
                    self._target_intent
                    if self._target_intent is not None
                    else (PatchIntent.PATCH if self._files else PatchIntent.CREATE)
                )
                if bundle.intent is not expected_intent:
                    raise AuthoringProtocolError(
                        f"PatchBundle intent must be {expected_intent.value}"
                    )
                expected_contract = json.loads(
                    self._governed_prompt(
                        prompt,
                        kind=kind,
                        protocol_failure=protocol_failure,
                    ).split(_HOST_INPUT_MARKER, 1)[1]
                )["patch_contract"]
                for field_name, actual in (
                    ("allowed_edit_scope", list(bundle.allowed_edit_scope)),
                    ("preserve_requirements", list(bundle.preserve_requirements)),
                    ("target_diagnostics", list(bundle.target_diagnostics)),
                    ("declared_tests", list(bundle.declared_tests)),
                    ("expected_artifacts", list(bundle.expected_artifacts)),
                ):
                    if actual != expected_contract[field_name]:
                        raise AuthoringProtocolError(
                            f"PatchBundle {field_name} differs from the host contract"
                        )
                updated = bundle.apply(
                    self._files,
                    allowed_paths=self._allowed_edit_scope,
                )
                # Python ignores terminal blank lines, but provider output may
                # nondeterministically include or omit the final newline. Bind
                # the executed/published source to one host-owned byte form so
                # semantically identical cold runs remain byte-identical. The
                # raw provider response remains in the audited model call.
                updated = {
                    path: content.rstrip(b"\r\n") + b"\n"
                    for path, content in updated.items()
                }
                if self._project_mode:
                    _validate_generated_project_source_files(updated)
                elif set(updated) != {self._source_path}:
                    raise AuthoringProtocolError(
                        "PatchBundle must produce exactly one executable entry module"
                    )
                source = updated[self._source_path].decode("utf-8")
            except (AuthoringProtocolError, UnicodeDecodeError) as exc:
                protocol_failure = (
                    f"DIAG-output-schema-violation: {type(exc).__name__}: {str(exc)[:800]}"
                )
                if protocol_attempt + 1 < MAX_PATCH_PROTOCOL_ATTEMPTS:
                    continue
                # ``model_output`` below is the only copy of the rejected text and
                # it dies with the exception: the generation loop converts this
                # into a failure *reason string*, so nothing downstream can ever
                # see what the model actually emitted.  A schema rejection is
                # undiagnosable without the bytes that were rejected -- "starts
                # with a Markdown fence" describes a shape, and several different
                # shapes produce it.  Carry a bounded, escaped prefix on the
                # message itself, which is the one channel that survives.
                excerpt = _rejected_output_excerpt(text)
                exhausted = RuntimeError(
                    "generated-CAD authoring exhausted strict PatchBundle repair: "
                    + protocol_failure
                    + f"; rejected output {excerpt}"
                )
                exhausted.model_output = text  # type: ignore[attr-defined]
                raise exhausted from exc
            self._files = updated
            self._bundles.append(bundle)
            self._bundle_prompt_kinds.append(kind)
            return source, total_input_tokens, total_output_tokens
        raise AssertionError("strict PatchBundle attempt loop fell through")


GenerationLoopFactory = Callable[..., GenerationLoop]
ArtifactVerifier = Callable[..., Any]
ReproducibilityRunner = Callable[..., Any]


# An axis run is the form a brief states an envelope in: "12 x 12 x 30 mm".
# Used to scope a multi-axis credit to the text that actually states the run,
# so a lone number equal to one axis keeps its own obligation.
_AXIS_RUN = re.compile(
    r"(?<![\w.])\d+(?:\.\d+)?(?:\s*[x\u00d7]\s*\d+(?:\.\d+)?)+(?![\w.])",
    re.IGNORECASE,
)
_NUMBER_WORD_SPAN = re.compile(
    # Derived from the table rather than restated beside it. Longest first so "seven"
    # cannot be consumed by a shorter alternative that shares its prefix.
    r"\b(?:" + "|".join(sorted(_HOLE_COUNT_WORDS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class _QuantitativeClaimCoverage:
    """Request-bound assertions carried generically from derived checks and reports."""

    checks: tuple[Mapping[str, Any], ...] = ()
    verified_feature_tokens: frozenset[str] = frozenset()
    blocking_failures: tuple[str, ...] = ()
    proven_measurement_facts: tuple[
        tuple[frozenset[str], tuple[float, ...], bool | None], ...
    ] = ()

    @classmethod
    def available_for_brief(cls, brief: str) -> _QuantitativeClaimCoverage:
        """Return every quantitative check the verifier can attempt for this fragment."""

        try:
            requirements, _structural = derive_generated_verification_requirements(brief)
        except VerificationContractError:
            return cls()
        return cls(
            checks=tuple(
                {
                    "check_id": item.check_id,
                    "kind": item.kind,
                    "expected": dict(item.expected),
                    "status": "prospective",
                }
                for item in requirements
                # Artifact integrity proves the ARTIFACT is well formed -- one
                # valid solid, a closed mesh.  It says nothing about any claim in
                # the brief, and it is asserted identically for every part, so it
                # can never distinguish one requirement from another.  Letting it
                # into the fact set made its ``require_watertight`` key mask the
                # English word "watertight", i.e. a brief asking for a WATERTIGHT
                # ENCLOSURE was certified by "the exported STL is a closed
                # manifold".  Those are unrelated claims: mesh topology is not
                # evidence that a physical part retains fluid under pressure.
                if item.check_id != ARTIFACT_INTEGRITY_CHECK_ID
            ),
            # Deliberately empty.  This field means "features a report has
            # actually OBSERVED passing", and only ``from_report`` may fill it,
            # from inspections whose status is literally "pass".  It was being
            # populated here from ``_requested_visual_feature_ids`` -- the
            # features the brief ASKS FOR, which nothing has verified yet.  Every
            # word of every brief therefore counted as verified evidence, so the
            # prospective mask consumed the entire brief and reported total
            # coverage for any input whatsoever.  Requesting something is not
            # evidence of it; that inversion is the exact failure this whole
            # verification stack exists to prevent.
            verified_feature_tokens=frozenset(),
        )

    @classmethod
    def from_report(
        cls,
        brief: str,
        report: Mapping[str, Any] | None,
    ) -> _QuantitativeClaimCoverage:
        """Bind only matching, successful report checks to their derived requirements."""

        if report is None or report.get("contract_version") != "lattice.cad-verification/2":
            return cls()
        try:
            requirements, _structural = derive_generated_verification_requirements(brief)
        except VerificationContractError:
            return cls()
        measured_checks = report.get("measured_checks")
        if not isinstance(measured_checks, Sequence) or isinstance(
            measured_checks, (str, bytes, bytearray)
        ):
            return cls()

        carried: list[Mapping[str, Any]] = []
        failures: list[str] = []
        for requirement in requirements:
            check = next(
                (
                    item
                    for item in measured_checks
                    if isinstance(item, Mapping)
                    and item.get("check_id") == requirement.check_id
                ),
                None,
            )
            if (
                check is None
                or check.get("tool_id") != requirement.check_id
                or check.get("expected") != dict(requirement.expected)
            ):
                failures.append(f"{requirement.check_id}=missing_or_contract_mismatch")
                continue
            status = check.get("status")
            if status not in {"pass", "verified_correct"}:
                failures.append(f"{requirement.check_id}={status or 'missing'}")
                continue
            actual = check.get("actual")
            assertions = actual.get("assertions") if isinstance(actual, Mapping) else None
            assertion_failed = False
            if isinstance(assertions, Mapping):
                for assertion_id, assertion in assertions.items():
                    assertion_status = (
                        assertion.get("status") if isinstance(assertion, Mapping) else None
                    )
                    if assertion_status != "verified_correct":
                        failures.append(
                            f"{requirement.check_id}.{assertion_id}="
                            f"{assertion_status or 'missing'}"
                        )
                        assertion_failed = True
            if assertion_failed:
                continue
            carried.append(
                {
                    "check_id": requirement.check_id,
                    "kind": requirement.kind,
                    "expected": dict(requirement.expected),
                    "actual": dict(actual) if isinstance(actual, Mapping) else {},
                    "status": status,
                }
            )
        feature_inspections = report.get("feature_inspections")
        verified_feature_tokens = frozenset(
            token
            for feature in (
                feature_inspections
                if isinstance(feature_inspections, Sequence)
                and not isinstance(feature_inspections, (str, bytes, bytearray))
                else ()
            )
            if isinstance(feature, Mapping) and feature.get("status") == "pass"
            for token in re.findall(r"[a-z]+", str(feature.get("feature_id", "")).casefold())
            if token not in {"artifact", "requested", "whole"}
        )
        return cls(
            checks=tuple(carried),
            verified_feature_tokens=verified_feature_tokens,
            blocking_failures=tuple(dict.fromkeys(failures)),
        )

    @staticmethod
    def _numeric_values(value: object) -> tuple[float, ...]:
        if isinstance(value, bool):
            return ()
        if isinstance(value, (int, float)):
            number = float(value)
            return (number,) if math.isfinite(number) else ()
        if isinstance(value, Mapping):
            return tuple(
                number
                for nested in value.values()
                for number in _QuantitativeClaimCoverage._numeric_values(nested)
            )
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            return tuple(
                number
                for nested in value
                for number in _QuantitativeClaimCoverage._numeric_values(nested)
            )
        return ()

    @staticmethod
    def _semantic_tokens(*identifiers: object) -> frozenset[str]:
        ignored = {
            "acknowledged",
            "actual",
            "artifact",
            "check",
            "deg",
            "expected",
            "gaps",
            "measurement",
            "metrology",
            "mm",
            "requirement",
            "tolerance",
        }
        return frozenset(
            token
            for identifier in identifiers
            for token in re.findall(r"[a-z]+", str(identifier).casefold())
            if token not in ignored
        )

    def _facts(self) -> tuple[tuple[frozenset[str], tuple[float, ...], bool | None], ...]:
        facts: list[tuple[frozenset[str], tuple[float, ...], bool | None]] = []
        for check in self.checks:
            check_id = str(check.get("check_id", ""))
            kind = str(check.get("kind", check_id))
            expected = check.get("expected")
            if not isinstance(expected, Mapping):
                continue
            actual = check.get("actual")
            assertions = actual.get("assertions") if isinstance(actual, Mapping) else None
            if isinstance(assertions, Mapping):
                for assertion_id, assertion in assertions.items():
                    if not isinstance(assertion, Mapping):
                        continue
                    expected_evidence = {
                        key: value
                        for key, value in assertion.items()
                        if str(key).startswith("expected")
                    }
                    if not expected_evidence and assertion_id in expected:
                        expected_evidence = {str(assertion_id): expected[assertion_id]}
                    boolean = next(
                        (
                            value
                            for value in expected_evidence.values()
                            if isinstance(value, bool)
                        ),
                        None,
                    )
                    facts.append(
                        (
                            self._semantic_tokens(
                                check_id,
                                kind,
                                assertion_id,
                                *expected_evidence,
                            ),
                            self._numeric_values(expected_evidence),
                            boolean,
                        )
                    )
                continue
            for expected_key, expected_value in expected.items():
                if "tolerance" in str(expected_key).casefold():
                    continue
                facts.append(
                    (
                        self._semantic_tokens(check_id, kind, expected_key),
                        self._numeric_values(expected_value),
                        expected_value if isinstance(expected_value, bool) else None,
                    )
                )
        return tuple(facts)

    def _masked_brief(self, brief: str) -> tuple[str, bool]:
        masked = list(brief)
        covered = False
        word_matches = tuple(re.finditer(r"[a-z]+", brief.casefold()))
        # A COUNT IS THE SAME CLAIM WHETHER THE BRIEF SPELLED IT OR WROTE A NUMERAL.
        #
        # Measured 2026-08-05 on the same proven fact, changing only the spelling:
        #
        #   numeral '6'   before ('feature-or-body-count',)  proving hole_count=6 -> ()
        #   worded 'six'  before ('worded-quantity',)        proving hole_count=6 -> ('worded-quantity',)
        #
        # so a worded quantity was undischargeable no matter what the kernel measured.
        # The capability run for "six through holes ... overall 90 x 25 x 12 mm" therefore
        # published a limitation reading "did not measure every stated ... feature count"
        # while `measured_facts.hole_count = 6` sat in the same artifact, produced by the
        # measurement its own requirement nominated. A message that describes a state which
        # is not the state is worse than no message.
        #
        # The words come from `_HOLE_COUNT_WORDS`, which already exists. There are several
        # copies of that table in this tree and this deliberately adds no further one.
        number_spans = tuple(
            (match.start(), match.end(), float(match.group(0)))
            for match in re.finditer(r"(?<![\w.])(?:\d+(?:\.\d+)?|\.\d+)(?![\w.])", brief)
        ) + tuple(
            (match.start(), match.end(), float(_HOLE_COUNT_WORDS[match.group(0).casefold()]))
            for match in _NUMBER_WORD_SPAN.finditer(brief)
        )
        # A MULTI-AXIS EXPECTATION IS A RUN OF NUMBERS, NOT A LOOSE VALUE.
        #
        # An envelope fact carries several expected values at once -- the standoff's
        # `overall_envelope` expects `size_mm [12.0, 12.0, 30.0]` -- because the brief
        # states it as an axis run, "12 x 12 x 30 mm". A lone number that merely equals
        # one of those axes is a DIFFERENT dimension that happens to share a value.
        #
        # Measured 2026-08-05 on an unseen brief, through the live path:
        #
        #   "a hexagonal bar 12 mm across flats and 30 mm long with a 5 mm through
        #    bore, overall 12 x 12 x 30 mm, turned from 303 stainless steel"
        #
        # The across-flats "12" sits at offset 37 and "overall" at 97 -- a 58-character
        # gap, inside the 80-character context window below. So that lone 12 borrowed
        # the envelope's semantic token, matched the expected 12.0, and was masked.
        # Once the bore's 5 was also cleared no digits remained, the residual classifier
        # is number-driven, and the part published
        # `verified_for_stated_requirements` over a dimension it gets measurably wrong:
        # the produced hexagon measures 10.733 mm across two of its three flat pairs.
        #
        # The window is NOT the thing to re-tune. It was measured for the duplicated
        # envelope, where the first "50 mm" sits about 100 characters from "overall",
        # and narrowing it to exclude 58 would be a constant fitted to one brief. The
        # honest rule is structural: credit a multi-axis expectation only where the text
        # actually states an axis run. A restated envelope is still two runs and still
        # clears; the pillow brief's own base run "90 x 40 x 16 mm" is unaffected.
        #
        # Single-value facts keep masking every occurrence -- that behaviour is the
        # derived-check rule directly below and is not touched here.
        axis_run_spans = frozenset(
            (run.start() + number.start(), run.start() + number.end())
            for run in _AXIS_RUN.finditer(brief)
            for number in re.finditer(r"\d+(?:\.\d+)?|\.\d+", run.group(0))
        )
        # A DERIVED check may mask every occurrence of its value: it was derived FROM
        # the brief, so each occurrence is the same claim restated. A PROVEN
        # MEASUREMENT may not. One measurement settles one span, and treating it as
        # settling every equal number is a false green -- measured 2026-08-02 on this
        # exact code:
        #
        #   proven {bore, diameter} = 10
        #   "Create first bore diameter 10 mm and second bore diameter 10 mm."  -> ()
        #   "Create bore diameter 10 mm and plate thickness 10 mm."             -> ()
        #
        # One measured bore cleared a second stated bore, and cleared an unrelated
        # thickness that merely happened to share the number.
        #
        # So a proven fact masks AT MOST ONE span: the best-scoring candidate, ranked
        # by how many of its semantic tokens appear in the surrounding context and
        # tie-broken by position. Two identical bores tie, so only the first clears
        # and the second still raises its obligation; the unrelated thickness loses or
        # ties and is left standing either way.
        #
        # Requiring EVERY semantic token to appear was tried first and is wrong: the
        # token set is built from the requirement wording, the measurement name, its
        # kind and its dotted path, so it carries structural noise like "scalar" and
        # "measurements" that no brief contains. It rejected legitimate clears.
        proven = set(self.proven_measurement_facts)
        for fact in (*self._facts(), *self.proven_measurement_facts):
            semantic_tokens, expected_values, expected_boolean = fact
            is_proven = fact in proven
            matched = False
            best_span: tuple[int, int, int] | None = None
            for span_start, span_end, number in number_spans:
                if not any(
                    math.isclose(number, expected, rel_tol=0.0, abs_tol=1.0e-9)
                    for expected in expected_values
                ):
                    continue
                # See the axis-run note above: a multi-axis expectation is credited
                # only where the brief states an axis run, so a lone number that
                # merely equals one axis keeps its own obligation.
                if (
                    not is_proven
                    and len(expected_values) > 1
                    and (span_start, span_end) not in axis_run_spans
                ):
                    continue
                # Keep this 80-character window narrow: in a real brief the first
                # "50 mm" of a duplicated envelope sits about 100 characters from
                # "overall", so it remains unmasked instead of borrowing unrelated
                # evidence. Widening this window would create silent false greens.
                context_start = max(0, span_start - 80)
                context_end = min(len(brief), span_end + 80)
                context_tokens = set(
                    re.findall(r"[a-z]+", brief[context_start:context_end].casefold())
                )
                if semantic_tokens.isdisjoint(context_tokens):
                    continue
                if is_proven:
                    score = len(semantic_tokens & context_tokens)
                    if best_span is None or score > best_span[0]:
                        best_span = (score, span_start, span_end)
                    continue
                masked[span_start:span_end] = " " * (span_end - span_start)
                matched = True
            if is_proven and best_span is not None:
                _score, start, end = best_span
                masked[start:end] = " " * (end - start)
                matched = True
            if expected_boolean is True:
                matching_words = [
                    match for match in word_matches if match.group(0) in semantic_tokens
                ]
                matched = matched or bool(matching_words)
            if not matched:
                continue
            covered = True
            for match in word_matches:
                if (
                    match.group(0) in semantic_tokens
                    or match.group(0) in self.verified_feature_tokens
                ):
                    masked[match.start() : match.end()] = " " * (match.end() - match.start())
        return "".join(masked), covered

    def unverified_requirements(self, brief: str) -> tuple[str, ...]:
        masked, _covered = self._masked_brief(brief)
        if not masked.strip():
            return ()
        return unverified_artifact_quantitative_requirement_fragment(masked)

    def proves_claim_in(self, wording: str) -> bool:
        _masked, covered = self._masked_brief(wording)
        return covered

    def fully_covers_semantics(self, wording: str) -> bool:
        masked, covered = self._masked_brief(wording)
        residual_tokens = re.findall(r"[a-z]+", masked.casefold())
        return covered and all(
            token in _GEOMETRY_INSPECTION_IGNORED_TOKENS
            for token in residual_tokens
        )


def explain_blocking_failures(details: Sequence[str], report: Any) -> tuple[str, ...]:
    """Decorate failure ids with their reason, for the message only.

    CALLED AFTER EVERY FILTER, ON PURPOSE. These ids are compared exactly, twice:

        details = [detail for detail in details if detail != generic]   # equality
        ... if detail not in coverage_gaps                              # set membership

    so a suffixed id stops matching filters built to remove it. Attaching the reason inside
    `_verification_failure_details` was tried on 2026-08-06 and reverted the same hour --
    `test_unattempted_material_claim_publishes_preliminary` went from publishing to raising,
    because a detail that should have been recognised as a coverage gap no longer matched
    the set. A part refused, to gain a diagnostic.

    Here nothing downstream compares the result: it goes straight into the exception message.

    WHAT IT BUYS. Measured across two V8 runs, the complete set of lines blocking parts whose
    geometry had VERIFIED was one vision refusal carrying its note and three
    `check:hole_pattern_metrology:not_attempted` carrying nothing. `not_attempted` is the one
    status that satisfies the goal in neither direction -- the measurement did not run, so
    the claim is neither proven nor refused for a stated reason -- and the reason was already
    on the record, as `actual["reason"]` and `message`, from a `_MeasurementUnavailable`.
    """

    reasons: dict[str, str] = {}
    for item in getattr(report, "measured_checks", ()) or ():
        actual = getattr(item, "actual", None)
        reason = ""
        if isinstance(actual, Mapping):
            reason = str(actual.get("reason") or "").strip()
        reason = reason or str(getattr(item, "message", "") or "").strip()
        if reason:
            reasons[str(getattr(item, "check_id", ""))] = reason

    explained: list[str] = []
    for detail in details:
        parts = detail.split(":")
        # The vision half already carries its note from the details builder.
        reason = reasons.get(parts[1]) if detail.startswith("check:") and len(parts) > 2 else None
        explained.append(f"{detail} ({reason[:180]})" if reason else detail)
    return tuple(explained)


def _verification_failure_details(report: Any) -> tuple[str, ...]:
    # SAY WHAT THE INSPECTOR SAW, NOT ONLY THAT IT REFUSED.
    #
    # `missing_or_failed` carries terse ids -- "feature:requested-01-ring:fail" --
    # and the model's own note explaining what it saw sits on
    # `report.feature_inspections[].note`, unread. Measured 2026-07-31, vision is
    # FIVE OF SIX refusals on the gearbox bench and every one of them is on geometry
    # that verified correct, so it is the dominant blocker in the pipeline; and its
    # reason was not recoverable from the run's own record. A gate that refuses
    # without a readable reason cannot be improved, only guessed at.
    notes = {
        str(getattr(item, "feature_id", "")): str(getattr(item, "note", "") or "").strip()
        for item in (getattr(report, "feature_inspections", ()) or ())
        if str(getattr(item, "status", "")) != "pass"
    }

    # THE SAME INSTRUCTION, APPLIED TO THE MEASUREMENT HALF OF THE REPORT.
    #
    # The note lookup above was built for `feature:` details only, so a vision refusal
    # explained itself and a MEASUREMENT that did not run said nothing at all. Measured
    # 2026-08-06 across two V8 runs, the complete set of lines blocking parts whose
    # geometry had verified:
    #
    #     feature:whole_artifact:fail (The rendered artifact is a continuous, unbroken
    #                                  ring lacking the required split gap.)
    #     check:hole_pattern_metrology:not_attempted     x3
    #
    # The reason exists on both keys already -- `verification_adapters` builds the
    # not_attempted result with `"actual": {"reason": str(exc)}` and `"message": str(exc)`
    # from a `_MeasurementUnavailable` -- and neither reached the one line a reader gets.
    #
    # `not_attempted` is the status that cannot satisfy the goal in either direction: the
    # measurement did not run, so the claim is neither proven nor refused for a stated
    # reason. It is also the most common thing standing between a verified solid and a
    # published part.
    def _with_note(detail: str) -> str:
        # Ids are emitted as "<kind>:<id>:<status>"; the note belongs to <id>.
        parts = detail.split(":")
        if len(parts) <= 2:
            return detail
        if detail.startswith("feature:"):
            note = notes.get(parts[1])
        else:
            # `check:` DETAILS ARE IDENTIFIERS, NOT PROSE. Attaching the reason here was
            # tried on 2026-08-06 and reverted the same hour: these strings are compared
            # for equality further down this function --
            #
            #     generic = f"check:{check.check_id}:{check.status}"
            #     details = [detail for detail in details if detail != generic]
            #
            # -- so a suffixed detail stops matching and survives a filter that used to
            # remove it. Measured cost: `test_unattempted_material_claim_publishes_
            # preliminary` went from publishing preliminary to raising
            #
            #     generated CAD did not pass visual verification:
            #     check:acknowledged_requirement_gaps:not_attempted (hard-part claims
            #     evaluated with explicit per-assertion evidence methods)
            #
            # A part that used to publish now refuses, which is a worse trade than the
            # diagnostic was worth. The reason still needs surfacing -- `not_attempted` is
            # the one status that satisfies the goal in neither direction -- but on a field
            # nothing keys off, not by lengthening an identifier.
            return detail
        return f"{detail} ({note[:180]})" if note else detail

    details = [_with_note(detail) for detail in report.missing_or_failed]
    for check in report.measured_checks:
        assertions = check.actual.get("assertions")
        if not isinstance(assertions, Mapping):
            continue
        assertion_failures: list[str] = []
        for assertion_id, assertion in assertions.items():
            status = (
                assertion.get("status", "missing") if isinstance(assertion, Mapping) else "missing"
            )
            if status != "verified_correct":
                assertion_failures.append(
                    f"check:{check.check_id}:assertion:{assertion_id}:{status}"
                )
        if not assertion_failures:
            continue
        generic = f"check:{check.check_id}:{check.status}"
        details = [detail for detail in details if detail != generic]
        details.extend(assertion_failures)
    return tuple(dict.fromkeys(details))


def _verification_coverage_gap_details(report: Any) -> tuple[str, ...]:
    """Return unobserved material/process declarations, never measured defects."""

    details: list[str] = []
    for check in report.measured_checks:
        if check.check_id != ACKNOWLEDGED_GAP_CHECK_ID:
            continue
        assertions = check.actual.get("assertions")
        if not isinstance(assertions, Mapping):
            continue
        details.extend(
            f"check:{check.check_id}:assertion:{assertion_id}:not_attempted"
            for assertion_id, assertion in assertions.items()
            if isinstance(assertion_id, str)
            and assertion_id.startswith(("material:", "process:", "treatment:"))
            and isinstance(assertion, Mapping)
            and assertion.get("status") == "not_attempted"
        )
    return tuple(dict.fromkeys(details))


@dataclass(frozen=True, slots=True)
class _GeneratedRequirementScope:
    """Host-derived proof obligations for one otherwise free-form brief.

    The classifier is deliberately conservative.  It never converts an
    engineering claim into evidence; it only decides which independent proof
    categories must be present before the publication gate can pass.
    """

    analyses_required: bool
    assembly_required: bool
    manufacturing_required: bool
    mass_properties_required: bool
    semantic_properties_not_verifiable: tuple[str, ...]
    standards_review_required: bool
    unverified_quantitative_requirements: tuple[str, ...]

    @classmethod
    def from_brief(
        cls,
        brief: str,
        *,
        complete_brief: bool = True,
    ) -> _GeneratedRequirementScope:
        return cls(
            analyses_required=any(
                pattern.search(brief) is not None for pattern in _ANALYSIS_REQUIREMENT_PATTERNS
            ),
            assembly_required=_ASSEMBLY_REQUIREMENT_PATTERN.search(brief) is not None,
            manufacturing_required=(_MANUFACTURING_REQUIREMENT_PATTERN.search(brief) is not None),
            mass_properties_required=(_MASS_PROPERTY_REQUIREMENT_PATTERN.search(brief) is not None),
            semantic_properties_not_verifiable=_semantic_property_obligations(brief),
            standards_review_required=(_STANDARDS_REQUIREMENT_PATTERN.search(brief) is not None),
            unverified_quantitative_requirements=(
                unverified_artifact_quantitative_requirements(brief)
                if complete_brief
                else unverified_artifact_quantitative_requirement_fragment(brief)
            ),
        )

    @property
    def unsupported_capabilities(self) -> tuple[str, ...]:
        values: list[str] = []
        if self.analyses_required:
            values.append("analysis")
        if self.assembly_required:
            values.append("assembly")
        if self.manufacturing_required:
            values.append("manufacturing")
        if self.mass_properties_required:
            values.append("material-backed-mass-properties")
        if self.semantic_properties_not_verifiable:
            values.append("semantic-property-verification")
        if self.standards_review_required:
            values.append("standards-compliance")
        if self.unverified_quantitative_requirements:
            values.append("detailed-quantitative-verification")
        return tuple(values)

    def to_mapping(self) -> dict[str, object]:
        return {
            "analyses_required": self.analyses_required,
            "assembly_required": self.assembly_required,
            "manufacturing_required": self.manufacturing_required,
            "mass_properties_required": self.mass_properties_required,
            "semantic_properties_not_verifiable": list(
                self.semantic_properties_not_verifiable
            ),
            "standards_review_required": self.standards_review_required,
            "unverified_quantitative_requirements": list(self.unverified_quantitative_requirements),
            "unsupported_without_evidence": list(self.unsupported_capabilities),
        }


@dataclass(frozen=True, slots=True)
class _GeneratedRequirementVerification:
    """One canonical requirement's independently supportable proof contract."""

    requirement_id: str
    verification_method: str
    evidence_type: str | None
    supported: bool
    limitation: str | None
    analysis_dispatch: AnalysisRequirementDispatch | None = None

    def to_mapping(self) -> dict[str, object]:
        return {
            "analysis_dispatch": (
                None
                if self.analysis_dispatch is None
                else self.analysis_dispatch.model_dump(mode="json")
            ),
            "evidence_type": self.evidence_type,
            "limitation": self.limitation,
            "supported": self.supported,
            "verification_method": self.verification_method,
        }


_GENERIC_CALCULATION_INPUT_LABEL = re.compile(r"quantity_[1-9][0-9]*\Z")


def _calculation_inputs_for_requirement(
    record: RequirementRecord,
    state: UniversalProjectState,
) -> dict[str, CalculationInput]:
    """Bind only explicitly named canonical parameters to calculation inputs."""

    parameters_by_id = {parameter.id: parameter for parameter in state.spec.parameters}
    inputs: dict[str, CalculationInput] = {}
    for parameter_id in record.quantity_references:
        parameter = parameters_by_id.get(parameter_id)
        if parameter is None:
            continue
        input_id = parameter.symbol
        if _GENERIC_CALCULATION_INPUT_LABEL.fullmatch(input_id) is not None:
            continue
        if input_id in inputs or parameter.nominal is None:
            return {}
        units = parameter.original_units or parameter.canonical_units
        canonical_units = parameter.canonical_units
        if units is None or canonical_units is None:
            continue
        value = float(parameter.nominal)
        if parameter.original_units is not None:
            try:
                zero = normalize_quantity(0.0, parameter.original_units)
                one = normalize_quantity(1.0, parameter.original_units)
            except (TypeError, ValueError):
                continue
            scale = one.value - zero.value
            if (
                one.dimensions != zero.dimensions
                or not math.isfinite(scale)
                or scale == 0.0
            ):
                continue
            value = (value - zero.value) / scale
        expected_kinds = {
            definition.required_quantity_kinds.get(input_id, "scalar")
            for definition in _CALCULATION_REGISTRY.definitions
            if input_id in definition.required_inputs
        }
        if len(expected_kinds) > 1:
            return {}
        uncertainty = 0.0
        if parameter.tolerance is not None:
            uncertainty = max(
                abs(parameter.tolerance.lower or 0.0),
                abs(parameter.tolerance.upper or 0.0),
            )
        try:
            inputs[input_id] = CalculationInput(
                input_id=input_id,
                value=value,
                units=units,
                source_id=parameter.id,
                original_text=parameter.original_value_text,
                quantity_kind=(
                    next(iter(expected_kinds)) if expected_kinds else "scalar"
                ),
                uncertainty=uncertainty,
                uncertainty_units=(canonical_units if uncertainty else units),
                significant_figures=parameter.significant_figures or 6,
            )
        except (TypeError, ValueError):
            continue
    return inputs


def _uncovered_analysis_semantic_obligations(
    dispatch: AnalysisRequirementDispatch,
    obligations: Sequence[str],
) -> tuple[str, ...]:
    """Keep only semantic terms not covered by the selected service contract."""

    if dispatch.status != "verified_correct" or dispatch.receipt is None:
        return tuple(obligations)
    receipt = dispatch.receipt
    definition = _CALCULATION_REGISTRY.definition(receipt.service_id)
    contract_text = " ".join(
        (
            receipt.service_id,
            receipt.method,
            definition.domain,
            *receipt.equations,
            *definition.required_inputs,
            *definition.outputs,
            *(item.units for item in receipt.inputs),
            *(item.display_units for item in receipt.outputs),
        )
    )
    covered_terms = set(re.findall(r"[a-z]+", contract_text.casefold()))
    covered_terms.update(_GEOMETRY_INSPECTION_IGNORED_TOKENS)
    uncovered: list[str] = []
    for obligation in obligations:
        route, term, _status = obligation.split(":", 2)
        if route in {"material", "treatment"} or term not in covered_terms:
            uncovered.append(obligation)
    return tuple(uncovered)


def _analysis_inputs_cover_quantitative_requirements(
    wording: str,
    dispatch: AnalysisRequirementDispatch,
) -> bool:
    """Return whether every numeric fragment is an exact receipt input source."""

    if dispatch.status != "verified_correct" or dispatch.receipt is None:
        return False
    residual = wording
    for item in dispatch.receipt.inputs:
        original_text = item.original_text
        if not original_text:
            return False
        start = residual.casefold().find(original_text.casefold())
        if start < 0:
            return False
        residual = residual[:start] + " " * len(original_text) + residual[start + len(original_text) :]
    return not unverified_artifact_quantitative_requirement_fragment(residual)


def _is_conservatively_inspectable_geometry(wording: str) -> bool:
    """Separate opaque object labels from independently inspectable geometry."""

    if not wording.strip() or any(
        ord(character) > 0x7F or (ord(character) < 0x20 and character not in "\t\n\r")
        for character in wording
    ):
        return False
    normalized = wording.casefold()
    raw_tokens = re.findall(r"[a-z]+|\d+(?:\.\d+)?", normalized)
    semantic_tokens = [
        token for token in raw_tokens if token not in _GEOMETRY_INSPECTION_IGNORED_TOKENS
    ]
    if not semantic_tokens:
        return False

    def normalized_token(token: str) -> str:
        if token in {"teeth"}:
            return token
        if token.endswith("s") and token[:-1] in (
            _STATIC_BODY_FORM_TOKENS
            | _STATIC_FEATURE_TOKENS
            | _STATIC_SHAPE_MODIFIER_TOKENS
            | _STATIC_DIMENSION_TOKENS
        ):
            return token[:-1]
        return token

    tokens = [normalized_token(token) for token in semantic_tokens]
    bodies = {token for token in tokens if token in _STATIC_BODY_FORM_TOKENS}
    features = {token for token in tokens if token in _STATIC_FEATURE_TOKENS}
    shape_modifiers = {token for token in tokens if token in _STATIC_SHAPE_MODIFIER_TOKENS}
    appearances = {token for token in tokens if token in _STATIC_APPEARANCE_TOKENS}
    dimensions = {token for token in tokens if token in _STATIC_DIMENSION_TOKENS}
    has_number = any(re.fullmatch(r"\d+(?:\.\d+)?", token) for token in tokens)
    has_measurement = bool(dimensions and has_number)
    feature_pattern = (
        r"(?:holes?|bores?|slots?|ribs?|teeth|tooth|lobes?|grooves?|"
        r"openings?|bosses?|chamfers?|fillets?)"
    )
    count_pattern = (
        r"(?:\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|"
        r"nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
        r"seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|"
        r"sixty|seventy|eighty|ninety)"
    )
    has_counted_feature = (
        re.search(
            rf"\b{count_pattern}\s+(?:[a-z]+\s+){{0,3}}{feature_pattern}\b",
            normalized,
        )
        is not None
    )
    scoped_clause = (
        re.search(
            r"(?:,|;|\bwith\b|\bhaving\b|\boverall\b)",
            normalized,
        )
        is not None
    )
    known_tokens = (
        _GEOMETRY_INSPECTION_IGNORED_TOKENS
        | _GEOMETRY_INSPECTION_TOKENS
        | _STATIC_BODY_FORM_TOKENS
        | _STATIC_FEATURE_TOKENS
        | _STATIC_SHAPE_MODIFIER_TOKENS
        | _STATIC_APPEARANCE_TOKENS
        | _STATIC_DIMENSION_TOKENS
        | _STATIC_COUNT_WORDS
    )
    opaque_tokens = [
        token
        for token in tokens
        if token not in known_tokens and re.fullmatch(r"\d+(?:\.\d+)?", token) is None
    ]

    if not opaque_tokens:
        return bool(
            bodies
            or features
            or has_counted_feature
            or has_measurement
            or (appearances and shape_modifiers)
        )

    head = re.split(
        r"(?:,|;|\bwith\b|\bhaving\b|\boverall\b)",
        normalized,
        maxsplit=1,
    )[0]
    head_tokens = [
        normalized_token(token)
        for token in re.findall(r"[a-z]+|\d+(?:\.\d+)?", head)
        if token not in _GEOMETRY_INSPECTION_IGNORED_TOKENS
    ]
    head_words = [token for token in head_tokens if re.fullmatch(r"[a-z]+", token) is not None]
    if len(opaque_tokens) != 1 or not head_words or head_words[-1] != opaque_tokens[0]:
        return False

    # Opaque nouns are labels only. They cannot grant verification; a static
    # feature plus a second, independently inspectable witness must do so.
    secondary_witnesses = sum(
        (
            bool(shape_modifiers),
            has_measurement,
            has_counted_feature,
            bool(appearances and bodies - {"solid", "form", "geometry", "shape"}),
            bool(bodies - {"solid", "form", "geometry", "shape"}),
            len(features) > 1,
        )
    )
    return bool(
        features
        and secondary_witnesses
        and (scoped_clause or has_measurement or has_counted_feature)
    )


def _contains_unverified_property_morphology(wording: str) -> bool:
    """Catch residual behavioral/property modifiers that a noun slot could hide."""

    for token in re.findall(r"[a-z]+", wording.casefold()):
        if token in _GEOMETRY_INSPECTION_TOKENS or token in _GEOMETRY_INSPECTION_IGNORED_TOKENS:
            continue
        if token.endswith(
            (
                "able",
                "ible",
                "ing",
                "less",
                "proof",
                "resistant",
                "safe",
            )
        ):
            return True
    return False


def _measured_minimum_wall_mm(measured_facts: Mapping[str, Any] | None) -> float | None:
    """The measured minimum wall, or None when metrology did not produce one.

    Absence is meaningful and is preserved. `step_measurements.py:2818-2826` nulls a
    thickness that exceeds the smallest bounding-box extent -- a wall cannot be thicker
    than the part -- and `:967-970` never serializes None, so an incomplete or impossible
    measurement arrives here as a missing key and must stay `not_attempted` rather than
    become a fabricated zero.
    """

    if not isinstance(measured_facts, Mapping):
        return None
    scalars = measured_facts.get("scalar_measurements")
    if not isinstance(scalars, Mapping):
        return None
    value = scalars.get("minimum_wall_thickness_mm")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if not math.isfinite(value) or value < 0.0:
        return None
    return value


def _declared_manufacturing_report(
    record: RequirementRecord,
    *,
    declaration_context: str,
    observed_min_wall_mm: float | None = None,
) -> dict[str, Any]:
    # THE WALL IS MEASURED AND THE ASSERTION THAT JUDGES IT SAID NONE WAS SUPPLIED.
    #
    # `evaluate_declared_manufacturing_evidence` has accepted `observed_min_wall_mm`
    # since it was written, and `manufacturing.py:509-511` correctly reports
    # `not_attempted` when handed None. Nothing ever handed it anything: every
    # reference to that parameter lived inside its own function, and this call --
    # the only production caller -- omitted it.
    #
    # Measured 2026-08-05 across 463 retained part_ir.json files: 678 assertions in
    # 102 runs carry `observed_min_wall_mm: null`, `status: not_attempted` and
    # "No measured minimum wall was supplied for process evaluation." while
    # `measured_facts.scalar_measurements.minimum_wall_thickness_mm` sits finite in
    # the same artifact (verified 10.0 on a two-plate-stack base plate).
    #
    # The caller decides. This function has no measured facts of its own and must not
    # acquire any: the evidence document is also built BEFORE the part is executed
    # (:9623), where the wall genuinely does not exist yet, and that caller correctly
    # passes nothing.
    #
    # An absent measurement stays absent. `step_measurements.py:2818-2826` nulls a
    # thickness exceeding the smallest bounding-box extent and `:967-970` never
    # serializes None, so a missing scalar reaches here as None and still refuses
    # honestly. Supplying evidence where it exists is the whole change.
    inference = infer_manufacturing_process(declaration_context)
    declared_material = getattr(record, "declared", None)
    declared_kind = getattr(record, "declared_kind", None)
    if (
        declared_kind != "material"
        or not isinstance(declared_material, str)
        or not declared_material.strip()
    ):
        declared_material = None
    # A structured material declaration has precedence over prose: when this branch
    # carries one, the evaluator must not parse a second material from the wording or
    # use it as a tiebreak. Records without a material declaration retain the legacy
    # prose fallback, while process and treatment declarations cannot masquerade as
    # materials because their kind is carried separately.
    return evaluate_declared_manufacturing_evidence(
        declaration_context,
        declared_by=f"requirement:{record.id}",
        derived_process=inference.process,
        declared_material=declared_material,
        observed_min_wall_mm=observed_min_wall_mm,
    ).to_dict()


def _refuses_before_publication(
    *,
    blocking_checks: Sequence[tuple[str, CheckStatus]],
    supported_verifications: Sequence[Any],
) -> bool:
    """Whether to refuse here, where the reasons are still in hand.

    Both arms are refusals either way; this only decides WHICH refusal the caller
    is told about. A candidate with no supported requirement carries no
    credit-bearing rule, and `PublicationCandidate` rejects an empty rule set
    before it looks at the requested status -- so PRELIMINARY does not rescue it
    either, because that status lowers what is CLAIMED, not whether anything is
    proven.

    Refusing here reports every requirement's limitation. Letting it run on
    reaches the constructor's "candidate must declare at least one requirement
    rule", which names no requirement and no cause; that is the message a reader
    got for a part whose geometry verified correct, measured 2026-07-29.

    Zero mandatory requirements is deliberately the same answer: it is the same
    empty rule set, and it used to reach the same opaque error.
    """

    return bool(blocking_checks) or not supported_verifications


def _declares_material_or_process(record: RequirementRecord) -> bool:
    """Whether this requirement actually declares a material or process.

    A typed measurement record is authoritative about its own scope. It enters the
    declaration cohort only when its structured declaration fields say it carries a
    second, manufacturing obligation. This prevents a broad source span from turning
    geometry such as solid count into a declaration. Legacy declaration-only records
    retain the evaluator fallback because they have no measurement nomination.
    """

    if _declares_a_manufacturing_property(record):
        return True
    if _nominated_measurement(record) is not None:
        return False
    report = _declared_manufacturing_report(
        record,
        declaration_context=record.original_wording,
    )
    return any(
        isinstance(assertion, Mapping)
        and assertion.get("evidence_scope") == DECLARED_MATERIAL_PROCESS_SCOPE
        and assertion.get("status") in {"verified_correct", "verified_wrong"}
        for assertion in report.get("assertions", ())
    )


def _requirement_is_inapplicable(
    nomination: Mapping[str, Any], facts: Mapping[str, Any]
) -> bool:
    """Is this measurement absent BECAUSE the part lacks the feature it needs?

    Delegates to the typed layer's own rule rather than restating it. The gate and the
    binder must reach the same verdict or a part passes one and fails the other, and a
    second copy of which measurements are conditional is a second thing to drift --
    this codebase was bitten three times in one day by two lists that had to agree.
    """

    try:
        from design_planner.typed_requirements import (
            MEASUREMENTS_BY_NAME,
            _precondition_unmet,
        )
    except ImportError:
        return False
    entry = MEASUREMENTS_BY_NAME.get(str(nomination.get("measurement") or ""))
    if entry is None or entry.availability != "conditional":
        return False
    return _precondition_unmet(entry, facts)

def _nominated_measurement(record: RequirementRecord) -> Mapping[str, Any] | None:
    """The measurement the planner nominated to settle this requirement, if any.

    A nomination means an evidence METHOD exists -- a specific number the host knows
    how to take. It is not the evidence: whether the measurement agrees is decided at
    publication, against the artifact. Keeping those two apart is the whole point,
    because the classifiers below decide from WORDS whether a claim could in
    principle be inspected, and they were answering "no" for requirements the host
    could measure exactly.
    """

    # Read defensively. This is now consulted while CLASSIFYING a record, not only
    # while verifying one, and a record being classified may carry nothing but an id
    # and its wording. Attribute access would make "has no nomination" raise instead
    # of answering, which is the opposite of what a classifier owes its caller.
    threshold = getattr(record, "acceptance_threshold", None)
    if not isinstance(threshold, Mapping):
        return None
    path = threshold.get("path")
    if not isinstance(path, str) or not path:
        return None
    return threshold


def _generated_requirement_verification(
    record: RequirementRecord,
    *,
    declaration_context: str | None = None,
    calculation_inputs: Mapping[str, CalculationInput] | None = None,
    claim_coverage: _QuantitativeClaimCoverage | None = None,
    observed_min_wall_mm: float | None = None,
) -> _GeneratedRequirementVerification:
    """Infer only inspectable geometry; every other proof method fails closed."""

    wording = record.original_wording.strip()
    # A requirement the typed layer PROVED against a real measurement is settled, and
    # nothing below can improve on that. The classifiers under here read the wording:
    # they decide from words whether a claim could in principle be inspected. A
    # measurement that already compared a stated number to a measured one has
    # answered the question those classifiers are still guessing at, so consulting
    # them can only turn a proven requirement back into an unprovable one -- which is
    # exactly the failure that stopped every part from publishing.
    nomination = _nominated_measurement(record)
    if nomination is not None:
        return _GeneratedRequirementVerification(
            requirement_id=record.id,
            verification_method="typed requirement measurement",
            evidence_type=f"measurement:{nomination['path']}",
            supported=True,
            limitation=None,
        )
    scope = _GeneratedRequirementScope.from_brief(
        wording,
        complete_brief=False,
    )
    applicable_coverage = (
        _QuantitativeClaimCoverage.available_for_brief(wording)
        if claim_coverage is None
        else claim_coverage
    )
    unverified_quantitative_requirements = applicable_coverage.unverified_requirements(wording)
    targeted_measurement = (
        applicable_coverage.proves_claim_in(wording) and not unverified_quantitative_requirements
    )
    measurement_covers_semantics = (
        targeted_measurement and applicable_coverage.fully_covers_semantics(wording)
    )
    declared_method = (
        None
        if record.verification_method is None
        else " ".join(record.verification_method.casefold().replace("_", " ").split())
    )
    unsupported_reasons: list[str] = []
    required_method = "contained geometry inspection"
    manufacturing_declaration_supported = False
    analysis_dispatch: AnalysisRequirementDispatch | None = None
    analysis_supported = False
    analysis_inputs_cover_quantities = False

    if declared_method is not None and not scope.analyses_required:
        required_method = declared_method
        if declared_method not in _SUPPORTED_INSPECTION_METHODS:
            unsupported_reasons.append(
                f"declared verification method {declared_method!r} is not "
                "provided by the generated geometry verifier"
            )
    if scope.analyses_required:
        analysis_dispatch = _CALCULATION_REGISTRY.dispatch_requirement(
            record.id,
            wording,
            {} if calculation_inputs is None else calculation_inputs,
        )
        required_method = analysis_dispatch.method or "solver-backed analysis"
        analysis_supported = analysis_dispatch.status == "verified_correct"
        analysis_inputs_cover_quantities = _analysis_inputs_cover_quantitative_requirements(
            wording,
            analysis_dispatch,
        )
        if not analysis_supported:
            unsupported_reasons.append(
                f"analysis dispatch {analysis_dispatch.status}: "
                f"{analysis_dispatch.limitation or 'calculation did not verify correctly'}"
            )
    if scope.assembly_required:
        required_method = "assembly demonstration and interference inspection"
        unsupported_reasons.append("governed mate, motion, and interference evidence is required")
    if scope.manufacturing_required:
        # Capture needs the whole brief; ATTRIBUTION does not.
        #
        # A part's material and process live in different clauses, so evaluating one
        # clause can never hold both -- that is why the context is the brief. But
        # whether THIS requirement declares anything is a property of its own wording,
        # and `_declares_material_or_process` already answers that correctly from
        # `record.original_wording`.
        #
        # Without this split the whole-brief context credited a requirement that
        # declares nothing. Measured: a clause reading "draft angle at least 2 degrees",
        # for which `_declares_material_or_process` is False, came back with
        # material_declaration, process_declaration and material_process_consistency all
        # `verified_correct` under `declared_material_process`, on the strength of a
        # material stated somewhere else entirely. A requirement was then supportable on
        # evidence that was not about it.
        declares_manufacturing = _declares_material_or_process(record)
        manufacturing_report = _declared_manufacturing_report(
            record,
            observed_min_wall_mm=observed_min_wall_mm,
            declaration_context=(
                record.original_wording
                if declaration_context is None or not declares_manufacturing
                else declaration_context
            ),
        )
        counts = manufacturing_report.get("counts_by_scope")
        declared_counts = (
            counts.get(DECLARED_MATERIAL_PROCESS_SCOPE)
            if isinstance(counts, Mapping)
            else None
        )
        declared_statuses = {
            assertion.get("status")
            for assertion in manufacturing_report.get("assertions", ())
            if isinstance(assertion, Mapping)
            and assertion.get("evidence_scope") == DECLARED_MATERIAL_PROCESS_SCOPE
        }
        required_method = DECLARED_FROM_BRIEF_METHOD
        if (
            isinstance(declared_counts, Mapping)
            and declared_counts.get("verified_correct") == 3
            and declared_statuses == {"verified_correct"}
        ):
            manufacturing_declaration_supported = True
        elif "verified_wrong" in declared_statuses:
            unsupported_reasons.append(
                "declared material/process consistency is verified_wrong"
            )
        else:
            unsupported_reasons.append(
                "declared material/process evidence is not_verifiable"
            )
    if scope.mass_properties_required:
        required_method = "material-backed calculation"
        unsupported_reasons.append("governed material and density evidence is required")
    uncovered_semantic_obligations = (
        ()
        if manufacturing_declaration_supported
        else scope.semantic_properties_not_verifiable
    )
    if analysis_dispatch is not None:
        uncovered_semantic_obligations = _uncovered_analysis_semantic_obligations(
            analysis_dispatch,
            uncovered_semantic_obligations,
        )
    if uncovered_semantic_obligations and (
        any(
            obligation.startswith(("material:", "treatment:"))
            for obligation in uncovered_semantic_obligations
        )
        or not _is_conservatively_inspectable_geometry(wording)
    ):
        required_method = "controlled semantic property verification"
        unsupported_reasons.append(
            "semantic property claims are not_verifiable from rendered geometry: "
            + ", ".join(uncovered_semantic_obligations)
        )
    if scope.standards_review_required:
        required_method = "qualified compliance review"
        unsupported_reasons.append("controlled standards content and qualified review are required")
    if unverified_quantitative_requirements and not analysis_inputs_cover_quantities:
        required_method = "requirement-targeted dimensional inspection"
        unsupported_reasons.append(
            "not every quantitative constraint has a requirement-targeted measurement"
        )
    elif (
        targeted_measurement
        and not analysis_supported
        and not manufacturing_declaration_supported
    ):
        required_method = "radial blade pattern measurement"
    if not manufacturing_declaration_supported and not measurement_covers_semantics and (
        any(
            pattern.search(wording) is not None
            for pattern in _NON_INSPECTION_REQUIREMENT_PATTERNS
        )
        or _contains_unverified_property_morphology(wording)
    ):
        required_method = "demonstration or test"
        unsupported_reasons.append(
            "behavioral or performance wording cannot be proven by static geometry inspection"
        )
    if (
        not analysis_supported
        and not manufacturing_declaration_supported
        and not measurement_covers_semantics
        and not _is_conservatively_inspectable_geometry(wording)
    ):
        required_method = "unavailable unclassified verification"
        unsupported_reasons.append(
            "residual claim semantics were not conservatively classifiable as "
            "static geometry or appearance"
        )

    if unsupported_reasons:
        return _GeneratedRequirementVerification(
            requirement_id=record.id,
            verification_method=required_method,
            evidence_type=None,
            supported=False,
            limitation="; ".join(dict.fromkeys(unsupported_reasons)),
            analysis_dispatch=analysis_dispatch,
        )

    evidence_type = (
        analysis_dispatch.evidence_type
        if analysis_supported and analysis_dispatch is not None
        else (
            DECLARED_MATERIAL_PROCESS_SCOPE
            if manufacturing_declaration_supported
            else (
                _GENERATED_DIMENSIONAL_EVIDENCE_TYPE
                if record.quantity_references or targeted_measurement
                else _GENERATED_GEOMETRY_EVIDENCE_TYPE
            )
        )
    )
    return _GeneratedRequirementVerification(
        requirement_id=record.id,
        verification_method=required_method,
        evidence_type=evidence_type,
        supported=True,
        limitation=None,
        analysis_dispatch=analysis_dispatch,
    )


_TYPED_PROOF_LOGGER = logging.getLogger(__name__)


def _construction_hints_enabled() -> bool:
    """Is the planner-authored construction hint switched on?

    Default OFF, on via `LATTICE_CONSTRUCTION_HINTS=1`, resolved at call time.

    Off by default for two reasons. It costs an extra provider call per part, and a cost
    should prove it pays for itself before being charged to everyone. And it perturbs
    the router call sequence that the reservation and spend-accounting tests assert --
    those guard fail-closed behaviour, and quietly changing what they see to enable an
    unproven feature is the wrong trade.
    """

    return os.environ.get("LATTICE_CONSTRUCTION_HINTS", "0").strip() in {"1", "true", "yes"}


@dataclass(frozen=True, slots=True)
class _PreparedGeneratedCad:
    result: PartResult
    source_path: str
    source_bytes: bytes
    source_files: Mapping[str, bytes]
    source_sha256: str
    paths: Mapping[str, Path]
    hashes: Mapping[str, str]
    sizes: Mapping[str, int]
    containment_backend: str
    declared_output_structure: Mapping[str, int]
    measured_facts: Mapping[str, Any]
    model_usage: tuple[ModelUsage, ...]
    construction_record: Mapping[str, object]
    construction_witness_manifest: Mapping[str, object] | None
    workspace_revision_id: str | None = None
    plugin_binding: _ToolPluginBinding | None = None
    frozen_artifacts: FrozenGeneratedArtifacts | None = None
    project_runtime: GeneratedProjectRuntimeResult | None = None


class _ExactGeneratedModuleModel:
    """Provider-free adapter returning one already-governed source module."""

    exact_source_output = True
    governed_generated_authoring_version = 1

    @property
    def model_id(self) -> str:
        return authoring_model_id()

    def __init__(self, source: str) -> None:
        self._source = source

    def complete(
        self,
        prompt: str,
        max_tokens: int = GENERATED_CAD_DEFAULT_COMPLETION_TOKENS,
    ) -> tuple[str, int, int]:
        del prompt, max_tokens
        return self._source, 0, 0


class _SelectedRecipeModel(_ExactGeneratedModuleModel):
    """Exact selected source with the same accounting surface as authoring."""

    def __init__(self, source: str, *, source_path: str, usage: ModelUsage) -> None:
        super().__init__(source)
        self._source_path = source_path
        self._usage = (usage,)

    @property
    def usage(self) -> tuple[ModelUsage, ...]:
        return self._usage

    @property
    def usage_tainted(self) -> bool:
        return False

    @property
    def source_files(self) -> Mapping[str, bytes]:
        return {self._source_path: self._source.encode("utf-8")}

    @property
    def bundles(self) -> tuple[PatchBundle, ...]:
        return ()

    @property
    def applied_prompt_kind(self) -> PromptKind:
        return PromptKind.INITIAL_IMPLEMENTATION


class _GeneratedCadProjectModuleBuilder:
    """Build project modules through the same contained single-part proof."""

    def __init__(
        self,
        host: GeneratedCadExecutor,
        *,
        request: GeneratedCadRequest,
        contained_runner: Any,
        store: OwnerPrivateArtifactStore,
        identity: GeneratedExecutionIdentity,
        prebuilt: _PreparedGeneratedCad,
        cancelled: Any,
        deadline: float,
    ) -> None:
        self._host = host
        self._request = request
        self._contained_runner = contained_runner
        self._store = store
        self._identity = identity
        self._auth_key = host._tool_plugin_host_key()
        self._prebuilt = prebuilt
        self._cancelled = cancelled
        self._deadline = deadline

    def _check_interruption(self, cancellation: CancellationToken) -> None:
        cancellation.raise_if_requested()
        if self._cancelled is not None and self._cancelled.is_set():
            cancellation.cancel()
            cancellation.raise_if_requested()
        if time.monotonic() >= self._deadline:
            raise GeneratedProjectRuntimeError("generated project module deadline elapsed")

    @staticmethod
    def _logical_key(ref: FrozenArtifactRef) -> str:
        return f"objects/{ref.sha256}/content.bin"

    def _auth_payload(
        self,
        module: GeneratedModuleSpec,
        *,
        source_ref: FrozenArtifactRef,
        step_ref: FrozenArtifactRef,
        stl_ref: FrozenArtifactRef,
        containment_backend: str,
        verification_sha256: str,
    ) -> dict[str, object]:
        return {
            "containment_backend": containment_backend,
            "execution_identity": {
                "plugin_hash": self._identity.plugin_hash,
                "policy_hash": self._identity.policy_hash,
                "prompt_hash": self._identity.prompt_hash,
                "tool_hash": self._identity.tool_hash,
            },
            "module_id": module.module_id,
            "module_sha256": generated_module_sha256(module),
            "source": source_ref.to_mapping(),
            "source_sha256": module.source_sha256,
            "step": {
                "logical_key": self._logical_key(step_ref),
                **step_ref.to_mapping(),
            },
            "stl": {
                "logical_key": self._logical_key(stl_ref),
                **stl_ref.to_mapping(),
            },
            "verification_sha256": verification_sha256,
        }

    def _auth_tag(self, payload: Mapping[str, object]) -> str:
        return hmac.new(
            self._auth_key,
            b"lattice.generated-project-module-build/v1\x00" + _canonical(dict(payload)),
            hashlib.sha256,
        ).hexdigest()

    def _freeze_candidate(
        self,
        module: GeneratedModuleSpec,
        candidate: _PreparedGeneratedCad,
        cancellation: CancellationToken,
    ) -> GeneratedModuleBuild:
        self._check_interruption(cancellation)
        if candidate.source_bytes != module.source.encode("utf-8"):
            raise GeneratedProjectRuntimeError(
                f"module {module.module_id!r} execution changed its governed source"
            )
        if candidate.containment_backend != self._prebuilt.containment_backend:
            raise GeneratedProjectRuntimeError(
                f"module {module.module_id!r} changed containment backend"
            )
        frozen = candidate.frozen_artifacts
        if frozen is None:
            source_ref = self._store.freeze_bytes(
                candidate.source_bytes,
                expected_sha256=module.source_sha256,
                cancellation=cancellation,
                external_cancel=(self._cancelled.is_set if self._cancelled is not None else None),
                deadline=self._deadline,
            )
            step_ref = self._store.freeze_file(
                candidate.paths["step"],
                expected_sha256=candidate.hashes["step"],
                expected_size=candidate.sizes["step"],
                cancellation=cancellation,
                external_cancel=(self._cancelled.is_set if self._cancelled is not None else None),
                deadline=self._deadline,
            )
            stl_ref = self._store.freeze_file(
                candidate.paths["stl"],
                expected_sha256=candidate.hashes["stl"],
                expected_size=candidate.sizes["stl"],
                cancellation=cancellation,
                external_cancel=(self._cancelled.is_set if self._cancelled is not None else None),
                deadline=self._deadline,
            )
        else:
            source_ref = frozen.source
            step_ref = frozen.step
            stl_ref = frozen.stl
        for ref in (source_ref, step_ref, stl_ref):
            self._store.read_bytes(ref)
        verification = dict(candidate.measured_facts)
        verification_sha256 = hashlib.sha256(_canonical(verification)).hexdigest()
        auth_payload = self._auth_payload(
            module,
            source_ref=source_ref,
            step_ref=step_ref,
            stl_ref=stl_ref,
            containment_backend=candidate.containment_backend,
            verification_sha256=verification_sha256,
        )
        return GeneratedModuleBuild(
            module_id=module.module_id,
            module_sha256=generated_module_sha256(module),
            source_sha256=module.source_sha256,
            step_digest=step_ref.sha256,
            step_size=step_ref.size_bytes,
            step_logical_key=self._logical_key(step_ref),
            stl_digest=stl_ref.sha256,
            stl_size=stl_ref.size_bytes,
            stl_logical_key=self._logical_key(stl_ref),
            portable_facts={
                "frozen_source": source_ref.to_mapping(),
                "host_binding_hmac": self._auth_tag(auth_payload),
                "verification": verification,
                "verification_sha256": verification_sha256,
            },
            containment_backend=candidate.containment_backend,
        )

    def build_module(
        self,
        module: GeneratedModuleSpec,
        *,
        scratch_dir: Path,
        cancellation: CancellationToken,
    ) -> GeneratedModuleBuild:
        self._check_interruption(cancellation)
        if (
            module.path == self._prebuilt.source_path
            and module.source.encode("utf-8") == self._prebuilt.source_bytes
        ):
            return self._freeze_candidate(module, self._prebuilt, cancellation)

        model = _ExactGeneratedModuleModel(module.source)
        loop = self._host.generation_loop_factory(
            model=model,
            runner=self._contained_runner,
            trust_mode="generated_cad",
            admit_survivors=False,
        )
        brief = PartBrief(
            brief_id=f"module-{module.source_sha256[:24]}",
            title=f"Generated project module {module.module_id}",
            category="generated_cad",
            description=self._request.brief,
            parameters={},
            assertions=(),
            allow_no_assertions=True,
            **_manufacturing_process_fields(self._request.brief),
            output_root=scratch_dir / "runs",
        )
        result = loop.generate_part(brief)
        self._check_interruption(cancellation)
        if result.source != module.source:
            raise GeneratedProjectRuntimeError(
                f"module {module.module_id!r} execution substituted source"
            )
        candidate = self._host._prepare_candidate(
            self._request,
            result,
            source_path=module.path,
            model_usage=self._prebuilt.model_usage,
            cancelled=self._cancelled,
            deadline=self._deadline,
            rebuild_parameters={},
            declared_output_structure={"expected_solid_count": 1},
        )
        self._check_interruption(cancellation)
        return self._freeze_candidate(module, candidate, cancellation)

    def validate_cached_build(
        self,
        module: GeneratedModuleSpec,
        *,
        build: GeneratedModuleBuild,
        cancellation: CancellationToken,
    ) -> bool:
        self._check_interruption(cancellation)
        try:
            source_value = build.portable_facts["frozen_source"]
            verification = build.portable_facts["verification"]
            verification_sha256 = build.portable_facts["verification_sha256"]
            auth_tag = build.portable_facts["host_binding_hmac"]
            if (
                not isinstance(source_value, Mapping)
                or not isinstance(verification, Mapping)
                or not isinstance(verification_sha256, str)
                or _SHA256.fullmatch(verification_sha256) is None
                or not isinstance(auth_tag, str)
                or _SHA256.fullmatch(auth_tag) is None
            ):
                return False
            source_ref = FrozenArtifactRef.from_mapping(source_value)
            step_ref = FrozenArtifactRef(
                sha256=build.step_digest,
                size_bytes=build.step_size,
                logical_id=f"sha256-{build.step_digest}",
            )
            stl_ref = FrozenArtifactRef(
                sha256=build.stl_digest,
                size_bytes=build.stl_size,
                logical_id=f"sha256-{build.stl_digest}",
            )
            reproducibility = verification["reproducibility"]
            if not isinstance(reproducibility, Mapping):
                return False
        except (KeyError, TypeError, ValueError, GeneratedArtifactFreezeError):
            return False
        expected_auth_tag = self._auth_tag(
            self._auth_payload(
                module,
                source_ref=source_ref,
                step_ref=step_ref,
                stl_ref=stl_ref,
                containment_backend=build.containment_backend,
                verification_sha256=verification_sha256,
            )
        )
        return (
            source_ref.sha256 == module.source_sha256
            and source_ref.size_bytes == len(module.source.encode("utf-8"))
            and build.containment_backend == self._prebuilt.containment_backend
            and hashlib.sha256(_canonical(dict(verification))).hexdigest() == verification_sha256
            and hmac.compare_digest(auth_tag, expected_auth_tag)
            and verification.get("canonical_stl_sha256") == build.stl_digest
            and verification.get("canonical_stl_size_bytes") == build.stl_size
            and verification.get("is_valid") is True
            and reproducibility.get("clean_execution_count") == 2
            and reproducibility.get("source_sha256") == module.source_sha256
            and reproducibility.get("step_sha256") == build.step_digest
            and reproducibility.get("step_size_bytes") == build.step_size
            and reproducibility.get("stl_sha256") == build.stl_digest
            and reproducibility.get("stl_size_bytes") == build.stl_size
            and build.step_logical_key == self._logical_key(step_ref)
            and build.stl_logical_key == self._logical_key(stl_ref)
            and self._store.is_valid(source_ref)
            and self._store.is_valid(step_ref)
            and self._store.is_valid(stl_ref)
        )


class _BoundedViewportCapture:
    def __init__(self, capture: Any, *, cancelled: Any, deadline: float) -> None:
        self._capture = capture
        self._cancelled = cancelled
        self._deadline = deadline

    def _is_cancelled(self) -> bool:
        return self._cancelled is not None and self._cancelled.is_set()

    def capture(self, model: object, view_id: str) -> bytes:
        if self._is_cancelled():
            raise VerificationContractError("generated-CAD verification was canceled")
        if time.monotonic() >= self._deadline:
            raise VerificationContractError("generated-CAD verification deadline elapsed")
        bounded = getattr(self._capture, "capture_bounded", None)
        if callable(bounded):
            return bounded(
                model,
                view_id,
                cancel_probe=self._is_cancelled,
                deadline=self._deadline,
            )
        result = self._capture.capture(model, view_id)
        if self._is_cancelled() or time.monotonic() >= self._deadline:
            raise VerificationContractError("generated-CAD verification deadline elapsed")
        return result


class _BoundedMeasurementRunner:
    def __init__(self, measurements: Any, *, cancelled: Any, deadline: float) -> None:
        self._measurements = measurements
        self._cancelled = cancelled
        self._deadline = deadline

    def _is_cancelled(self) -> bool:
        return self._cancelled is not None and self._cancelled.is_set()

    def run(self, model: object, check_id: str) -> Mapping[str, Any]:
        if self._is_cancelled():
            raise VerificationContractError("generated-CAD verification was canceled")
        if time.monotonic() >= self._deadline:
            raise VerificationContractError("generated-CAD verification deadline elapsed")
        bounded = getattr(self._measurements, "run_bounded", None)
        if callable(bounded):
            return bounded(
                model,
                check_id,
                cancel_probe=self._is_cancelled,
                deadline=self._deadline,
            )
        result = self._measurements.run(model, check_id)
        if self._is_cancelled() or time.monotonic() >= self._deadline:
            raise VerificationContractError("generated-CAD verification deadline elapsed")
        return result


def _terms_settled_by_measurement() -> frozenset[str]:
    """Words the measurement catalogue can settle, so vision is never asked them.

    Read from the catalogue, never restated here.
    """

    try:
        from design_planner.typed_requirements import terms_settled_by_measurement
    except ImportError:
        return frozenset()
    return terms_settled_by_measurement()

def _terms_settled_by_this_parts_nominations(canonical_state: Any) -> tuple[str, ...]:
    """Words THIS part's own blocking requirements settle.

    A word may only lose its render gate to a requirement the publication gate is
    ALREADY GOING TO HOLD AGAINST THE ARTIFACT AND THAT CAN FAIL. Every clause of
    that sentence is load-bearing, and each one closes a way to delete a check:

      mandatory          the hold filters `record.mandatory` (see
                         `_nominated_measurement_verdicts`), so a non-mandatory
                         nomination never blocks anything
      nominates a
      measurement        a requirement with no nomination proves nothing here
      availability
      == "always"        a CONDITIONAL measurement whose precondition is unmet
                         binds `not_applicable`, which `blocked_nominations`
                         deliberately does NOT block. Suppressing a render gate on
                         one of those would leave the word checked by nothing
      value +
      comparison        a valueless nomination is failed for having no value to
                         compare, so the name alone buys nothing
      direction         unit does not change the absence baseline; an existence word
                         is not settled when zero/false satisfies `equals 0`, `at_most`
                         a non-negative value, or `at_least` a non-positive value

    The result is the union over the entries THOSE requirements actually nominated
    -- never the global catalogue union. A part nominating `overall_size_x` must
    not drop the render gate on "shaft": an overall size measures nothing about
    being a shaft.
    """

    try:
        from design_planner.typed_requirements import Comparison, MEASUREMENTS_BY_NAME
    except ImportError:  # pragma: no cover - no catalogue, no suppression
        return ()
    # Derive accepted comparison vocabulary from the typed catalogue. This exact
    # handled set is a fail-closed contract: adding an operator disables suppression
    # until its absence semantics are implemented deliberately.
    comparison_vocabulary = get_args(Comparison)
    handled_comparisons = frozenset(("equals", "at_least", "at_most"))
    if frozenset(comparison_vocabulary) != handled_comparisons:
        return ()
    settled: set[str] = set()
    spec = getattr(canonical_state, "spec", None)
    for record in getattr(spec, "requirements", ()) or ():
        if not getattr(record, "mandatory", False):
            continue
        nomination = _nominated_measurement(record)
        if nomination is None:
            continue
        if nomination.get("value") is None or not nomination.get("comparison"):
            continue
        entry = MEASUREMENTS_BY_NAME.get(str(nomination.get("measurement") or ""))
        if entry is None or entry.availability != "always":
            continue
        # DIRECTION MATTERS. "Can this check fail?" is not the same question as
        # "does it prove the WORD?". An existence word may only be settled by a
        # nomination that cannot pass when the feature is absent. The absence
        # baseline is zero/false for catalogue units. For the complete comparison
        # vocabulary: `equals` passes absence only at value 0; `at_most` passes
        # absence at every value >= 0; `at_least` passes absence at every value <= 0.
        # Exclude all three cases, regardless of unit. This closes the original
        # `inner_boundary_count at_most 0` hole and its non-count equivalents.
        comparison = str(nomination.get("comparison") or "")
        if comparison not in handled_comparisons:
            continue
        # Typed requirements validate this as a finite numeric value before it
        # reaches publication; the guard above is the fail-closed boundary for a
        # missing value.
        value = float(nomination["value"])
        absence_satisfies = (
            (comparison == "equals" and value == 0.0)
            or (comparison == "at_most" and value >= 0.0)
            or (comparison == "at_least" and value <= 0.0)
        )
        if absence_satisfies:
            continue
        settled.update(entry.settles_when_nominated)
    return tuple(sorted(settled))


def _requested_visual_feature_ids(
    brief: str, settled_by_nomination: Sequence[str] = ()
) -> tuple[str, ...]:
    """Words a RENDER must confirm, after metrology has claimed what it can.

    `settled_by_nomination` defaults to empty so every caller that has no design
    spec -- the identity-hash record, and the artifact-level bench diagnostic --
    gets byte-identical behaviour to before. Suppression is opt-in and only the
    publication path, which holds the spec, passes anything.

    The caller supplies WORDS, already reduced from the entries its qualifying
    requirements actually nominated. It must never pass the global union: a part
    nominating `overall_size_x` would then drop the render gate on "shaft", which
    measures nothing about being a shaft.
    """

    phrases = [
        _VISUAL_FEATURE_PREFIX.sub("", phrase.strip()).strip()
        for phrase in _VISUAL_FEATURE_SEPARATOR.split(brief)
    ]
    phrases = [phrase for phrase in phrases if phrase]
    feature_ids = ["whole_artifact"]
    for index, phrase in enumerate(phrases[:MAX_GENERATED_CAD_VISUAL_FEATURES], start=1):
        words = _VISUAL_FEATURE_WORD.findall(phrase.lower())
        if not words:
            continue
        # The shared allowlist router is the classification authority. A phrase
        # carrying a quantity stays wholly in typed metrology; otherwise only its
        # visible geometry reaches vision, while every other term remains in the
        # semantic not_verifiable obligations derived from the same source text.
        routes = [route_verification_term(word) for word in words]
        if "quantitative" in routes:
            continue
        visual_words = [
            word
            for word, route in zip(words, routes, strict=True)
            if route == "visible_geometry"
        ]
        # ONE FEATURE PER WORD, not one feature per phrase.
        #
        # Joining them produced ids like
        # `requested-01-hollow-rectangular-block-bore-deck-opening-wall-flange`:
        # seven distinct features vision had to confirm as a single atomic check. Any
        # one of them missing failed the whole part and named none of them, so a
        # reader could not tell whether the geometry was wrong or the description was
        # unreasonable. Measured 2026-07-30: a crankcase and a piston were both
        # refused this way with no indication which feature was absent.
        #
        # Splitting cannot make a correct part fail -- the same words are checked
        # either way -- and it turns "everything failed" into "the flange is missing".
        # A word a MEASUREMENT can settle never goes to vision. Measured 2026-07-31:
        # "rectangular block deck pocket hole" was refused with
        # `feature:requested-01-hole:fail`, and the produced part measures
        # `hole_count = 1`. The hole was there; vision could not see it from the
        # canonical views and refused a correct part for a fact the kernel had counted.
        #
        # Vision is for what only a render can show -- overall form, proportion,
        # whether the thing looks like the thing. Anything countable belongs to
        # metrology, which cannot be fooled by a viewing angle. Nothing goes
        # unverified: these terms are exactly the ones the typed layer nominates a
        # measurement for.
        measured_terms = _terms_settled_by_measurement()
        nominated_terms = {
            str(term).strip().lower() for term in settled_by_nomination if str(term).strip()
        }
        seen: set[str] = set()
        for word in visual_words:
            if word in measured_terms or word in nominated_terms:
                continue
            slug = word[:96].strip("-")
            if not slug or slug in seen:
                continue
            seen.add(slug)
            feature_ids.append(f"requested-{index:02d}-{slug}")
            if len(feature_ids) - 1 >= MAX_GENERATED_CAD_VISUAL_FEATURES:
                return tuple(feature_ids)
    return tuple(feature_ids)


def _generated_verification_requirements(
    brief: str,
    *,
    nominated_measurements: Sequence[str] = (),
) -> tuple[tuple[CheckRequirement, ...], tuple[CheckRequirement, ...]]:
    return derive_generated_verification_requirements(
        brief, nominated_measurements=nominated_measurements
    )


def _reconcile_continuity_narrative(report: VerificationReport) -> VerificationReport:
    integrity = next(
        (item for item in report.measured_checks if item.check_id == ARTIFACT_INTEGRITY_CHECK_ID),
        None,
    )
    solid_count = integrity.actual.get("solid_count") if integrity is not None else None
    if (
        not isinstance(solid_count, (int, float))
        or isinstance(solid_count, bool)
        or solid_count == 1
    ):
        return report
    count = int(solid_count) if float(solid_count).is_integer() else solid_count
    replacement_note = (
        f"Measured artifact contains {count} solids; single-part continuity is not established."
    )
    reconciled = tuple(
        replace(feature, note=replacement_note)
        if feature.feature_id == "whole_artifact"
        or "single" in feature.note.casefold()
        or "continuous solid" in feature.note.casefold()
        else feature
        for feature in report.feature_inspections
    )
    return replace(report, feature_inspections=reconciled)


def _has_required_not_verifiable(report: VerificationReport) -> bool:
    required = set(report.required_check_ids)
    return any(
        item.check_id in required and item.status == "not_verifiable"
        for item in report.measured_checks
    )


_MANUFACTURING_DECLARATION_KINDS = frozenset({"material", "process", "treatment"})


def _manufacturing_requirement_ids(canonical_state: Any) -> frozenset[str]:
    """Which mandatory requirements are manufacturing-relevant.

    DERIVED ONCE. This was computed in two places from different inputs, and they disagreed.
    The evidence-document builder accepted a record carrying a structured declaration; the
    publication check rebuilt the set from the wording predicate alone. That predicate keys on
    a PROCESS word -- "Material shall be brass." is False, while "Machined block from 6061-T6
    aluminium ..." is True only because it says "Machined".

    Measured 2026-08-05: a brass knob whose material clause carried no process word produced an
    empty set at the publication site and refused with "the brief states a material, process or
    manufacturing constraint that no mandatory requirement records", while its canonical record
    carried mandatory=true, declared="brass", declared_kind="material" and its evidence document
    carried three verified_correct assertions. The message was false and the part was correct.

    Both routes are kept. The wording route is the only one for a record that describes a
    process without a structured declaration.
    """

    return frozenset(
        record.id
        for record in canonical_state.spec.requirements
        if record.mandatory
        and (
            _GeneratedRequirementScope.from_brief(
                record.original_wording,
                complete_brief=False,
            ).manufacturing_required
            or _declares_a_manufacturing_property(record)
        )
    )


def _declares_a_manufacturing_property(record: Any) -> bool:
    """Does this record carry a structured material, process or treatment declaration?

    Read from the fields the planner already populated, so nothing here re-decides from
    prose what the declaration says.
    """

    declared = getattr(record, "declared", None)
    kind = getattr(record, "declared_kind", None)
    return (
        isinstance(declared, str)
        and bool(declared.strip())
        and kind in _MANUFACTURING_DECLARATION_KINDS
    )


def _has_required_measurement_outage(report: VerificationReport) -> bool:
    required = set(report.required_check_ids)
    return any(
        item.check_id in required
        # Only the verifier's explicit infrastructure outcomes stop repair.
        # `not_run` remains a failure so unknown or ambiguous defects cannot be
        # silently reclassified as infrastructure.
        and item.status in {"not_verifiable", "not_attempted"}
        for item in report.measured_checks
    )


_DIMENSIONAL_FAILURE_PATTERN = re.compile(
    r"\bbbox_size_([xyz])_mm measured "
    r"(None|[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)"
)


def _actionable_dimensional_repair_feedback(
    feedback: str,
    *,
    overall_size_mm: tuple[float, float, float] | None,
    tolerance_mm: float | None,
) -> str:
    """Turn terse assertion output into a bounded, host-owned repair directive."""

    if not feedback or overall_size_mm is None or tolerance_mm is None:
        return feedback
    try:
        structured = json.loads(feedback)
    except (TypeError, ValueError):
        structured = None
    if isinstance(structured, Mapping) and "deterministic_repair" in structured:
        return feedback
    findings: dict[str, float | None] = {}
    for match in _DIMENSIONAL_FAILURE_PATTERN.finditer(feedback):
        raw_measured = match.group(2)
        findings[match.group(1)] = (
            None if raw_measured == "None" else float(raw_measured)
        )
    if not findings:
        return feedback

    lines = [
        "HARD OVERALL-ENVELOPE CONSTRAINT VIOLATION: the final solid bounding box "
        "must meet every host-owned axis requirement; do not relax or reinterpret it."
    ]
    for axis_index, axis in enumerate("xyz"):
        if axis not in findings:
            continue
        measured = findings[axis]
        required = overall_size_mm[axis_index]
        minimum = required - tolerance_mm
        maximum = required + tolerance_mm
        measured_text = "unavailable" if measured is None else f"{measured} mm"
        lines.append(
            f"{axis.upper()} axis: measured overall extent {measured_text}; required "
            f"{required} mm with tolerance {tolerance_mm} mm "
            f"(acceptable range {minimum} to {maximum} mm)."
        )
        if measured is not None:
            delta = measured - required
            if delta > tolerance_mm:
                lines.append(
                    f"Repair the {axis.upper()} extent toward {required} mm; it is "
                    f"currently {delta:.12g} mm larger than the required value."
                )
            elif delta < -tolerance_mm:
                lines.append(
                    f"Repair the {axis.upper()} extent toward {required} mm; it is "
                    f"currently {-delta:.12g} mm smaller than the required value."
                )
    lines.append("Underlying deterministic check: " + feedback.strip())
    return "\n".join(lines).replace("\x00", "")[:MAX_GENERATED_CAD_FAILURE_CHARS]


_BOOLEAN_GEOMETRY_CHAIN_METHODS = frozenset(
    {"add", "combine", "cut", "cutBlind", "cutThruAll", "intersect", "union"}
)
_GEOMETRY_CHAIN_METHODS = frozenset(
    {
        "add",
        "box",
        "cboreHole",
        "chamfer",
        "circle",
        "combine",
        "cskHole",
        "cut",
        "cutBlind",
        "cutThruAll",
        "cylinder",
        "extrude",
        "fillet",
        "hole",
        "intersect",
        "loft",
        "polyline",
        "rect",
        "revolve",
        "shell",
        "sphere",
        "sweep",
        "union",
    }
)


@dataclass(frozen=True, slots=True)
class _AuthoredSourceMap:
    """Factual line anchors in authored source; never a claim of blame."""

    parameter_bindings: Mapping[str, str]
    geometry_operations: tuple[Mapping[str, str], ...]

    def location_for(self, fact: str) -> str | None:
        """Return a location only on an unambiguous parameter-name match."""

        candidates = sorted(
            location
            for name, location in self.parameter_bindings.items()
            if _fact_matches_parameter(fact, name)
        )
        return candidates[0] if len(candidates) == 1 else None


def _fact_matches_parameter(fact: str, parameter: str) -> bool:
    """Match only on exact token identity, never on substring resemblance."""

    fact_tokens = [token for token in re.split(r"[^a-z0-9]+", fact.casefold()) if token]
    parameter_tokens = {
        token for token in re.split(r"[^a-z0-9]+", parameter.casefold()) if token
    }
    if not fact_tokens or not parameter_tokens:
        return False
    discriminating = [
        token for token in fact_tokens if token not in {"mm", "size", "bbox", "value"}
    ]
    return bool(discriminating) and all(
        token in parameter_tokens for token in discriminating
    )


def _authored_source_map(source: str) -> _AuthoredSourceMap:
    """Index authored geometry source by line, so repair feedback carries location."""

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return _AuthoredSourceMap(parameter_bindings={}, geometry_operations=())
    bindings: dict[str, str] = {}
    seen_operations: set[tuple[str, int, int]] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            bindings.setdefault(
                node.targets[0].id,
                f"{node.lineno}:{node.col_offset}",
            )
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _GEOMETRY_CHAIN_METHODS
        ):
            # A Call in a fluent chain starts at the head of the whole
            # expression, so every method would report one shared column. The
            # attribute's own end position lands on the method name itself.
            seen_operations.add(
                (
                    node.func.attr,
                    node.func.end_lineno or node.lineno,
                    node.func.end_col_offset or node.col_offset,
                )
            )
    operations = tuple(
        {"operation": name, "location": f"{lineno}:{col}"}
        for name, lineno, col in sorted(
            seen_operations,
            key=lambda item: (item[1], item[2], item[0]),
        )
    )
    return _AuthoredSourceMap(
        parameter_bindings=dict(sorted(bindings.items())),
        geometry_operations=operations,
    )


_BBOX_ASSERTION_AXIS_INDEX = {
    "bbox_size_x_mm": 0,
    "bbox_size_y_mm": 1,
    "bbox_size_z_mm": 2,
}


def _measured_axis_extent(
    measured_facts: Mapping[str, object], fact: str
) -> list[float] | None:
    """Report the measured min/max faces behind a failing bounding-box size.

    A size alone does not say WHICH face overran, so an author correcting it has
    to re-derive the arithmetic it already got wrong. The extents are read from
    the same measured record as the size; nothing is inferred.
    """

    index = _BBOX_ASSERTION_AXIS_INDEX.get(fact)
    if index is None:
        return None
    bbox = measured_facts.get("bbox_mm")
    if not isinstance(bbox, Mapping):
        return None
    extent: list[float] = []
    for key in ("min", "max"):
        corner = bbox.get(key)
        if (
            not isinstance(corner, Sequence)
            or isinstance(corner, (str, bytes, bytearray))
            or len(corner) != 3
        ):
            return None
        value = corner[index]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        value = float(value)
        if not math.isfinite(value):
            return None
        extent.append(value)
    return extent


def _deterministic_repair_feedback_record(
    result: PartResult,
    brief: PartBrief,
    *,
    repair_attempt: int,
    source_path: str,
    preserve_requirement_ids: Sequence[str],
    previous_score: tuple[int, float] | None,
) -> tuple[dict[str, object], tuple[int, float]]:
    """Preserve deterministic assertion detail and make convergence measurable."""

    assertion_details: list[dict[str, object]] = []
    normalized_violation = 0.0
    source_map = _authored_source_map(result.source or "")
    for assertion in brief.assertions:
        raw_measured = result.measured_facts.get(assertion.fact)
        measured = (
            float(raw_measured)
            if not isinstance(raw_measured, bool)
            and isinstance(raw_measured, (int, float))
            and math.isfinite(float(raw_measured))
            else None
        )
        if measured is None:
            passed = False
            violation = 1.0
        elif assertion.operator == "within":
            violation = max(
                0.0,
                abs(measured - assertion.expected) - assertion.tolerance,
            )
            passed = violation == 0.0
        elif assertion.operator == "minimum":
            violation = max(0.0, assertion.expected - measured)
            passed = violation == 0.0
        else:
            violation = max(0.0, measured - assertion.expected)
            passed = violation == 0.0
        if passed:
            continue
        normalized_violation += violation / max(
            abs(assertion.expected),
            assertion.tolerance,
            1.0e-12,
        )
        detail: dict[str, object] = {
            "evidence_path": result.evidence.get("dimensional_assertions_path"),
            "expected": {
                "operator": assertion.operator,
                "tolerance": assertion.tolerance,
                "value": assertion.expected,
            },
            "measured": measured,
            "name": assertion.fact,
        }
        extent = _measured_axis_extent(result.measured_facts, assertion.fact)
        if extent is not None:
            # Which face overran, not only by how much. Measured, not inferred.
            detail["measured_extent_mm"] = extent
        assertion_details.append(
            {
                **detail,
                # An unambiguous binding or nothing. A guessed line is worse
                # than an absent one: it sends the author at the wrong code.
                "source_location": source_map.location_for(assertion.fact),
            }
        )
    score = (len(result.failure_reasons), round(normalized_violation, 12))
    prior_source = result.source or ""
    evidence_locations = {
        key: value
        for key, value in sorted(result.evidence.items())
        if key.endswith("_path") and isinstance(value, str)
    }
    record: dict[str, object] = {
        "assertion_failures": assertion_details,
        "authored_source_map": {
            "geometry_operations": [dict(item) for item in source_map.geometry_operations],
            "parameter_bindings": dict(source_map.parameter_bindings),
        },
        "evidence_locations": evidence_locations,
        "failure_reasons": list(result.failure_reasons),
        "improved_from_previous": (
            None if previous_score is None else score < previous_score
        ),
        "preserve_requirement_ids": list(preserve_requirement_ids),
        "prior_source": {
            "path": source_path,
            "sha256": hashlib.sha256(prior_source.encode("utf-8")).hexdigest(),
        },
        "repair_attempt": repair_attempt,
        "schema": "lattice.generated-cad-deterministic-repair/v1",
        "score": {
            "failure_count": score[0],
            "normalized_assertion_violation": score[1],
        },
        "verdict": result.verdict.value,
    }
    return record, score


def _deterministic_repair_prompt_kind(result: PartResult) -> PromptKind:
    reasons = " ".join(result.failure_reasons)
    routed = _prompt_kind_for_failure(reasons)
    return routed or PromptKind.DIMENSIONAL


def _deterministic_repair_prompt(record: Mapping[str, object]) -> str:
    """Serialize the structured repair contract within GenerationLoop's bound."""

    source_map = record.get("authored_source_map")
    geometry_operations = (
        source_map.get("geometry_operations", ())
        if isinstance(source_map, Mapping)
        else ()
    )
    failure_reasons = tuple(str(reason) for reason in record.get("failure_reasons", ()))
    joined_failures = " ".join(failure_reasons).casefold()
    topology_failure = any(
        marker in joined_failures
        for marker in ("non-manifold", "nonmanifold", "watertight")
    )
    empty_boolean_failure = "empty boolean operand" in joined_failures
    if topology_failure or empty_boolean_failure:
        # Preserve the authored Boolean call sites capable of producing the
        # measured failure. Empty-operand diagnostics carry the exact line:column;
        # put that factual call first rather than guessing from operation names.
        measured_locations = frozenset(
            re.findall(r"(?<!\d)(\d+:\d+)(?!\d)", joined_failures)
        )
        geometry_operations = tuple(
            sorted(
                geometry_operations,
                key=lambda item: (
                    not isinstance(item, Mapping)
                    or str(item.get("location", "")) not in measured_locations,
                    not isinstance(item, Mapping)
                    or f".{item.get('operation', '')}" not in joined_failures,
                    not isinstance(item, Mapping)
                    or item.get("operation") not in _BOOLEAN_GEOMETRY_CHAIN_METHODS,
                ),
            )
        )
    prompt_record = {
        "assertion_failures": [
            {
                **dict(item),
                "source_location": str(item.get("source_location") or "")[-256:],
            }
            for item in record.get("assertion_failures", ())
            if isinstance(item, Mapping)
        ][:8],
        # Line anchors in the author's own prior source. Carried so a failure
        # names where to edit, not only what is wrong.
        "authored_geometry_operations": [
            dict(item) for item in geometry_operations if isinstance(item, Mapping)
        ][:12],
        "failure_reasons": [
            str(reason)[:320] for reason in record.get("failure_reasons", ())
        ][:8],
        "improved_from_previous": record.get("improved_from_previous"),
        "preserve_requirement_ids": record.get("preserve_requirement_ids"),
        "prior_source": record.get("prior_source"),
        "repair_attempt": record.get("repair_attempt"),
        "schema": record.get("schema"),
        "score": record.get("score"),
        "verdict": record.get("verdict"),
    }
    payload = _canonical({"deterministic_repair": prompt_record}).decode("utf-8")
    if len(payload) > MAX_GENERATED_CAD_FAILURE_CHARS:
        prompt_record["failure_reasons"] = [
            str(reason)[:160] for reason in prompt_record["failure_reasons"][:4]
        ]
        payload = _canonical({"deterministic_repair": prompt_record}).decode("utf-8")
    # Source anchors are an aid, not a diagnosis. Shed them before the reasons
    # they annotate, and never let them turn a repairable failure terminal.
    for retained in (6, 3, 0):
        if len(payload) <= MAX_GENERATED_CAD_FAILURE_CHARS:
            break
        prompt_record["authored_geometry_operations"] = prompt_record[
            "authored_geometry_operations"
        ][:retained]
        payload = _canonical({"deterministic_repair": prompt_record}).decode("utf-8")
    if len(payload) > MAX_GENERATED_CAD_FAILURE_CHARS:
        raise GeneratedCadExecutionError(
            "structured deterministic repair feedback exceeded its bound",
            repairable=False,
        )
    return payload


def _finite_dimension_triplet(value: object) -> tuple[float, float, float] | None:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes, bytearray))
        or len(value) != 3
    ):
        return None
    dimensions: list[float] = []
    for item in value:
        if (
            isinstance(item, bool)
            or not isinstance(item, (int, float))
            or not math.isfinite(float(item))
        ):
            return None
        dimensions.append(float(item))
    return dimensions[0], dimensions[1], dimensions[2]


def _overall_envelope_repair_lines(check: Any) -> tuple[str, ...]:
    if str(getattr(check, "check_id", "")).split(":", 1)[0] != "overall_envelope":
        return ()
    expected = getattr(check, "expected", {})
    actual = getattr(check, "actual", {})
    if not isinstance(expected, Mapping) or not isinstance(actual, Mapping):
        return ()
    required_size = _finite_dimension_triplet(expected.get("size_mm"))
    raw_measured_size = actual.get(
        "size_mm",
        actual.get("dimensions_mm", actual.get("bbox_size_mm")),
    )
    if raw_measured_size is None and all(key in actual for key in ("x_mm", "y_mm", "z_mm")):
        raw_measured_size = [actual["x_mm"], actual["y_mm"], actual["z_mm"]]
    measured_size = _finite_dimension_triplet(raw_measured_size)
    raw_tolerance = expected.get("tolerance_mm")
    if (
        required_size is None
        or measured_size is None
        or isinstance(raw_tolerance, bool)
        or not isinstance(raw_tolerance, (int, float))
        or not math.isfinite(float(raw_tolerance))
        or float(raw_tolerance) < 0.0
    ):
        return ()
    tolerance = float(raw_tolerance)
    lines = [
        "overall envelope is a hard host-owned constraint; every axis must match "
        "the required final solid bounding box"
    ]
    for axis, measured, required in zip(
        "XYZ", measured_size, required_size, strict=True
    ):
        if abs(measured - required) <= tolerance:
            continue
        lines.append(
            f"{axis} axis measured {measured} mm versus required {required} mm "
            f"with tolerance {tolerance} mm; repair the final {axis} extent toward "
            f"{required} mm"
        )
    return tuple(lines) if len(lines) > 1 else ()


def _unambiguous_failure_source_location(
    source_map: _AuthoredSourceMap,
    facts: Sequence[str],
) -> str | None:
    locations = {
        location
        for fact in facts
        if (location := source_map.location_for(fact)) is not None
    }
    return next(iter(locations)) if len(locations) == 1 else None


def _repair_feedback(report: Any, *, source: str = "") -> str:
    lines = ["Independent CAD verification gaps:"]
    source_map = _authored_source_map(source)
    for feature in report.feature_inspections:
        if feature.status == "fail":
            detail = feature.note or "visibly contradicted in the canonical views"
            location = _unambiguous_failure_source_location(
                source_map,
                (feature.feature_id,),
            )
            anchor = "" if location is None else f" at source {location}"
            lines.append(f"feature {feature.feature_id}{anchor}: {detail}")
    for check in report.measured_checks:
        if check.status in {"fail", "verified_wrong"}:
            expected = check.expected if isinstance(check.expected, Mapping) else {}
            actual = check.actual if isinstance(check.actual, Mapping) else {}
            location = _unambiguous_failure_source_location(
                source_map,
                (
                    check.check_id,
                    *(key for key in expected if isinstance(key, str)),
                    *(key for key in actual if isinstance(key, str)),
                ),
            )
            anchor = "" if location is None else f" at source {location}"
            envelope_lines = _overall_envelope_repair_lines(check)
            if envelope_lines:
                lines.extend(
                    f"check {check.check_id}{anchor}: {detail}"
                    for detail in envelope_lines
                )
                continue
            detail = check.message or check.status
            lines.append(f"check {check.check_id}{anchor}: {detail}")
    if len(lines) == 1:
        raise VerificationContractError(
            "CAD reauthoring requires an established authoring defect"
        )
    return "\n".join(lines).replace("\x00", "")[:MAX_GENERATED_CAD_FAILURE_CHARS]


def _diagnostic_class_for_failure(message: str) -> DiagnosticClass:
    """Classify a failure so the repair prompt addresses the actual defect.

    MATCHING IS SUBSTRING, AND SEVERAL PATTERNS ARE DELIBERATE STEMS -- "mass
    propert" has to keep matching both "mass property" and "mass properties", and
    "modulenotfound" has to keep matching "ModuleNotFoundError". Word-boundary
    matching was measured against the real rule set before being rejected: it
    changes 1 of 16 design-intent texts, still lands that one on the wrong class,
    and breaks "mass propert". The collisions are between WHOLE WORDS, so word
    boundaries cannot fix them.

    What fixes them is matching the STRUCTURED ID rather than the English prose
    around it. `_STRUCTURED_DIAGNOSTIC_PATTERNS` is consulted first for exactly that
    reason; see its own comment for the measured failure it repairs.
    """

    normalized = message.casefold()
    for classification, patterns in (
        *_STRUCTURED_DIAGNOSTIC_PATTERNS,
        *_DIAGNOSTIC_PATTERNS,
    ):
        if any(pattern in normalized for pattern in patterns):
            return classification
    return DiagnosticClass.RUNTIME_EXCEPTION


def _prompt_kind_for_failure(message: str) -> PromptKind | None:
    if not message.strip():
        return PromptKind.INITIAL_IMPLEMENTATION
    repair_kind = route_diagnostic(_diagnostic_class_for_failure(message))
    return None if repair_kind is None else repair_kind.authoring_prompt_kind


# A 64-bolt flange must not put 64 records in every stored artifact, and the placer
# needs the principal features rather than an inventory of every drilled hole.
_MAX_PORTABLE_MATING_FEATURES = 32


def _mating_feature_projection(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Axis, centre and diameter per mating feature. No kernel indices, bounded.

    Malformed entries are skipped rather than raised: this runs on the publication path,
    where an exception loses a part that was built and measured correctly.
    """

    if not isinstance(facts, Mapping):
        return []
    # THE RECORDS ARE NESTED, AND READING THE TOP LEVEL FINDS NOTHING.
    #
    # A contained result carries its geometry under `measured_geometry.facts`; the top
    # level holds bbox, volume and the censuses. The first version of this read
    # `facts["holes"]` directly and returned an empty list on every real part -- ten
    # tests passed because the FIXTURE had been written to match the implementation's
    # assumption instead of a retained cad-result.json.
    #
    # Both levels are searched so the function is correct wherever it is handed facts.
    nested = facts.get("measured_geometry")
    inner = nested.get("facts") if isinstance(nested, Mapping) else None
    sources = [facts] + ([inner] if isinstance(inner, Mapping) else [])
    projected: list[dict[str, Any]] = []
    for kind, key in (("bore", "holes"), ("cylinder", "cylindrical_surfaces")):
        entries = next(
            (
                source[key]
                for source in sources
                if isinstance(source.get(key), (list, tuple))
            ),
            None,
        )
        if not isinstance(entries, (list, tuple)):
            continue
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            axis = entry.get("axis")
            if not isinstance(axis, (list, tuple)) or len(axis) != 3:
                continue
            try:
                direction = [float(value) for value in axis]
                diameter = float(entry.get("diameter_mm"))
            except (TypeError, ValueError):
                continue
            if not all(math.isfinite(value) for value in (*direction, diameter)):
                continue
            feature: dict[str, Any] = {
                "axis": direction,
                "diameter_mm": diameter,
                "kind": kind,
            }
            centre = entry.get("center_mm")
            if isinstance(centre, (list, tuple)) and len(centre) == 3:
                try:
                    point = [float(value) for value in centre]
                except (TypeError, ValueError):
                    point = []
                if point and all(math.isfinite(value) for value in point):
                    feature["center_mm"] = point
            projected.append(feature)
    # Largest first, because when the cap trims, a 6 mm bolt hole is not what a part
    # mates on and a rod's 55 mm big end is.
    projected.sort(key=lambda item: item["diameter_mm"], reverse=True)
    return projected[:_MAX_PORTABLE_MATING_FEATURES]


def _portable_verification_facts(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Retain bounded evidence facts without leaking machine-local paths."""

    allowed = (
        "bounding_box_mm",
        "canonical_stl_sha256",
        "canonical_stl_size_bytes",
        "center_of_mass_mm",
        # Bounded scalar censuses. The full hole and cylindrical-surface records stay
        # inside containment because they are unbounded and carry kernel indices, but
        # dropping their COUNTS meant a verifier could not settle "no holes" either
        # way -- a measurement the kernel had already taken.
        "cylindrical_surface_count",
        "hole_count",
        "is_valid",
        "kind",
        "scalar_measurements",
        "solid_count",
        "source_sha256",
        "source_size_bytes",
        "stl_mesh",
        "tessellation",
        "volume_mm3",
    )
    selected = {key: facts[key] for key in allowed if key in facts}
    # THE AXES, ON THE SAME ARGUMENT THE COUNTS WERE ADDED ON.
    #
    # The comment above excludes the full hole and cylindrical-surface records for two
    # reasons: they are unbounded, and they carry kernel indices. Both are real and
    # neither forbids a projection of axis, centre and diameter -- there is no index in
    # it, and capping the list bounds it.
    #
    # Measured 2026-08-06: V8 run 7 ended with four interfering pairs after feedback had
    # removed 98.7% of the overlaps, every one a wrist pin driven through a connecting
    # rod. The rod's bore was measured on axis [0,1,0] and the pin on [0,0,1] -- they are
    # perpendicular, so the pin was never rotated. The kernel knew both axes and nothing
    # downstream could read either, which is exactly why the counts were added here.
    #
    # Emitted ONLY when a part has one. Content addressing is load-bearing: an
    # always-present key would re-identify every stored artifact that mates on nothing.
    features = _mating_feature_projection(facts)
    if features:
        selected["mating_features"] = features
    try:
        value = json.loads(_canonical(selected))
    except (TypeError, ValueError) as exc:
        raise GeneratedCadExecutionError(
            "contained verification returned non-portable evidence facts"
        ) from exc
    if not isinstance(value, dict):
        raise AssertionError("portable verification facts must be an object")
    return value


_REPLAY_CACHE_RECEIPT_KIND = "generated-cad-replay-result"
_REPLAY_CACHE_SCHEMA_VERSION = 1


def _replay_cache_receipt(
    ref: FrozenArtifactRef,
    *,
    cache_key: str,
    request_sha256: str,
    original_call_id: str,
) -> bytes:
    return _canonical(
        {
            "artifact": ref.to_mapping(),
            "cache_key": cache_key,
            "kind": _REPLAY_CACHE_RECEIPT_KIND,
            "original_call_id": original_call_id,
            "request_sha256": request_sha256,
            "schema_version": _REPLAY_CACHE_SCHEMA_VERSION,
        }
    )


def _parse_replay_cache_receipt(
    payload: bytes,
) -> tuple[FrozenArtifactRef, str, str, str]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise GeneratedCadExecutionError(
            "generated-CAD replay cache receipt is unreadable"
        ) from exc
    if (
        not isinstance(value, dict)
        or set(value)
        != {
            "artifact",
            "cache_key",
            "kind",
            "original_call_id",
            "request_sha256",
            "schema_version",
        }
        or value["schema_version"] != _REPLAY_CACHE_SCHEMA_VERSION
        or value["kind"] != _REPLAY_CACHE_RECEIPT_KIND
        or not isinstance(value["artifact"], Mapping)
        or not isinstance(value["cache_key"], str)
        or not _SHA256.fullmatch(value["cache_key"])
        or not isinstance(value["original_call_id"], str)
        or not value["original_call_id"]
        or not isinstance(value["request_sha256"], str)
        or not _SHA256.fullmatch(value["request_sha256"])
    ):
        raise GeneratedCadExecutionError("generated-CAD replay cache receipt has an invalid shape")
    return (
        FrozenArtifactRef.from_mapping(value["artifact"]),
        value["cache_key"],
        value["original_call_id"],
        value["request_sha256"],
    )


class GeneratedCadExecutor:
    """Generate one single-solid part and publish only verified opaque refs."""

    def __init__(
        self,
        root: str | Path,
        *,
        artifact_store: Any,
        router: Any,
        generation_loop_factory: GenerationLoopFactory = GenerationLoop,
        artifact_verifier: ArtifactVerifier = verify_generated_step_artifact_with_declared_structure,
        reproducibility_runner: ReproducibilityRunner = run_generated_part_source,
        verification_capture: Any | None = None,
        verification_inspector: Any | None = None,
        verification_measurements: Any | None = None,
        verification_max_iterations: int = DEFAULT_GENERATED_CAD_VERIFICATION_ITERATIONS,
        material_provenance: Sequence[Mapping[str, Any]] = (),
        deterministic_repair_max_attempts: int = (
            DEFAULT_GENERATED_CAD_DETERMINISTIC_REPAIR_ATTEMPTS
        ),
        prompt_registry: PromptRegistry | None = None,
        tool_plugin_evidence_authority: ToolPluginEvidenceAuthority | None = None,
    ) -> None:
        lexical_root = Path(os.path.abspath(os.fspath(Path(root).expanduser())))
        self._reject_symlink_components(lexical_root)
        lexical_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        self._reject_symlink_components(lexical_root)
        self.root = lexical_root.resolve(strict=True)
        if not callable(getattr(artifact_store, "publish_batch", None)):
            raise TypeError("generated-CAD executor requires an atomic artifact batch publisher")
        if not callable(generation_loop_factory):
            raise TypeError("generation_loop_factory must be callable")
        if not callable(artifact_verifier):
            raise TypeError("generated-CAD artifact verifier must be callable")
        if not callable(reproducibility_runner):
            raise TypeError("generated-CAD reproducibility runner must be callable")
        verification_adapters = (
            verification_capture,
            verification_inspector,
            verification_measurements,
        )
        if any(item is None for item in verification_adapters) and any(
            item is not None for item in verification_adapters
        ):
            raise TypeError("generated-CAD visual verification adapters must be all-or-none")
        if (
            not isinstance(verification_max_iterations, int)
            or isinstance(verification_max_iterations, bool)
            or not 1 <= verification_max_iterations <= 5
        ):
            raise ValueError("generated-CAD visual verification iterations must be between 1 and 5")
        if (
            isinstance(deterministic_repair_max_attempts, bool)
            or not isinstance(deterministic_repair_max_attempts, int)
            or not 0
            <= deterministic_repair_max_attempts
            <= MAX_GENERATED_CAD_DETERMINISTIC_REPAIR_ATTEMPTS
        ):
            raise ValueError(
                "generated-CAD deterministic repair attempts must be between 0 and "
                f"{MAX_GENERATED_CAD_DETERMINISTIC_REPAIR_ATTEMPTS}"
            )
        if all(item is not None for item in verification_adapters):
            if not callable(getattr(verification_capture, "capture", None)):
                raise TypeError("generated-CAD visual capture must implement capture")
            if not callable(getattr(verification_inspector, "inspect", None)):
                raise TypeError("generated-CAD visual inspector must implement inspect")
            if not callable(getattr(verification_measurements, "run", None)):
                raise TypeError("generated-CAD visual measurements must implement run")
        self.artifact_store = artifact_store
        self.router = router
        self.generation_loop_factory = generation_loop_factory
        self.artifact_verifier = artifact_verifier
        self.reproducibility_runner = reproducibility_runner
        self.verification_capture = verification_capture
        self.verification_inspector = verification_inspector
        self.verification_measurements = verification_measurements
        self.verification_max_iterations = verification_max_iterations
        self.deterministic_repair_max_attempts = deterministic_repair_max_attempts
        if isinstance(material_provenance, (str, bytes, bytearray)):
            raise TypeError("generated-CAD material provenance must be a sequence")
        self.material_provenance = tuple(material_provenance)
        self.prompt_registry = prompt_registry or PromptRegistry.load_default()
        if not isinstance(self.prompt_registry, PromptRegistry):
            raise TypeError("generated-CAD executor requires a verified PromptRegistry")
        if tool_plugin_evidence_authority is not None and not isinstance(
            tool_plugin_evidence_authority,
            ToolPluginEvidenceAuthority,
        ):
            raise TypeError("generated-CAD ToolPlugin evidence authority is invalid")
        self._tool_plugin_evidence_authority = tool_plugin_evidence_authority

    def _execution_tool_hash(self, *, containment_backend: str) -> str:
        return hashlib.sha256(
            _canonical(
                {
                    "artifact_contract": (GENERATED_CAD_ARTIFACT_CONTRACT_VERSION),
                    "artifact_freeze_graph": _implementation_fingerprint(
                        GeneratedArtifactFreezeGraph
                    ),
                    "artifact_freeze_store": _implementation_fingerprint(OwnerPrivateArtifactStore),
                    "artifact_verifier": _execution_callable_fingerprint(self.artifact_verifier),
                    "containment_backend": containment_backend,
                    "containment_probe": _implementation_fingerprint(detect_capabilities),
                    "cad_runner_tree": _implementation_tree_fingerprint(run_generated_part_source),
                    "distributions": _distribution_versions(),
                    "execution_graph": _implementation_fingerprint(EngineeringExecutionGraph),
                    "generation_loop_tree": _implementation_tree_fingerprint(
                        EngineeringExecutionGraph
                    ),
                    "generation_loop_factory": _execution_callable_fingerprint(
                        self.generation_loop_factory
                    ),
                    "generated_cad_orchestrator": _implementation_fingerprint(type(self)),
                    "recipe_generator_tree": _implementation_resource_tree_fingerprint(
                        RecipeAdmissionGate
                    ),
                    "generated_project_executor": _implementation_fingerprint(
                        GeneratedProjectExecutor
                    ),
                    "generated_project_runtime": _implementation_fingerprint(
                        GeneratedProjectRuntime
                    ),
                    "live_runner": _implementation_fingerprint(run_generated_part_source),
                    "module_builder_cache_boundary": _implementation_fingerprint(
                        _GeneratedCadProjectModuleBuilder
                    ),
                    "orchestrator_tree": _implementation_tree_fingerprint(GeneratedProjectRuntime),
                    "publication_tree": _implementation_tree_fingerprint(PublicationGate),
                    "reproducibility_runner": _execution_callable_fingerprint(
                        self.reproducibility_runner
                    ),
                    "runtime": _runtime_identity(),
                    "schema_version": 5,
                    "verification_max_iterations": (self.verification_max_iterations),
                    "verification_adapters": {
                        "capture": (
                            None
                            if self.verification_capture is None
                            else _execution_callable_fingerprint(self.verification_capture)
                        ),
                        "inspector": (
                            None
                            if self.verification_inspector is None
                            else _execution_callable_fingerprint(self.verification_inspector)
                        ),
                        "measurements": (
                            None
                            if self.verification_measurements is None
                            else _execution_callable_fingerprint(self.verification_measurements)
                        ),
                    },
                }
            )
        ).hexdigest()

    @staticmethod
    def _source_policy_hash() -> str:
        return hashlib.sha256(
            _canonical(
                {
                    "implementation": _implementation_fingerprint(validate_source),
                    "policy": "untrusted_recipe",
                    "schema_version": 2,
                }
            )
        ).hexdigest()

    @staticmethod
    def _reject_symlink_components(path: Path) -> None:
        for candidate in (path, *path.parents):
            if candidate.exists() and candidate.is_symlink():
                raise ValueError("generated-CAD root must not traverse a symlink")

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        descriptor = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
        )
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _tool_plugin_host_key(self) -> bytes:
        """Load or atomically create the host-only plugin evidence key."""

        governance_root = self.root / ".tool-plugin-host"
        try:
            governance_root.mkdir(mode=0o700, exist_ok=True)
            root_info = governance_root.lstat()
        except OSError as exc:
            raise GeneratedCadExecutionError(
                "generated-CAD ToolPlugin host storage is unavailable"
            ) from exc
        if (
            not stat.S_ISDIR(root_info.st_mode)
            or governance_root.is_symlink()
            or stat.S_IMODE(root_info.st_mode) & 0o077
            or (hasattr(os, "geteuid") and root_info.st_uid != os.geteuid())
        ):
            raise GeneratedCadExecutionError(
                "generated-CAD ToolPlugin host storage is not owner-private"
            )
        key_path = governance_root / "evidence.key"
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        payload = secrets.token_bytes(32)
        descriptor = -1
        created = False
        try:
            try:
                descriptor = os.open(key_path, flags, 0o600)
                created = True
            except FileExistsError:
                pass
            if descriptor >= 0:
                os.fchmod(descriptor, 0o600)
                offset = 0
                while offset < len(payload):
                    offset += os.write(descriptor, payload[offset:])
                os.fsync(descriptor)
        except OSError as exc:
            raise GeneratedCadExecutionError(
                "generated-CAD ToolPlugin evidence key could not be created"
            ) from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        if created:
            self._fsync_directory(governance_root)

        read_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = -1
        try:
            descriptor = os.open(key_path, read_flags)
            info = os.fstat(descriptor)
            key = os.read(descriptor, 33)
            at_path = os.stat(key_path, follow_symlinks=False)
        except OSError as exc:
            raise GeneratedCadExecutionError(
                "generated-CAD ToolPlugin evidence key is unavailable"
            ) from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) & 0o077
            or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())
            or (info.st_dev, info.st_ino) != (at_path.st_dev, at_path.st_ino)
            or len(key) != 32
        ):
            raise GeneratedCadExecutionError("generated-CAD ToolPlugin evidence key is invalid")
        return key

    def _tool_plugin_authority(self) -> ToolPluginEvidenceAuthority:
        authority = self._tool_plugin_evidence_authority
        if authority is None:
            authority = ToolPluginEvidenceAuthority(
                self._tool_plugin_host_key(),
                _TOOL_PLUGIN_GATE_FINGERPRINTS,
                _TOOL_PLUGIN_EXPECTED_CHECKS,
            )
            self._tool_plugin_evidence_authority = authority
        return authority

    @staticmethod
    def _tool_plugin_run_id(execution_id: str) -> str:
        return (
            "run-"
            + hashlib.sha256(
                ("generated-part-builder:" + execution_id).encode("utf-8")
            ).hexdigest()[:24]
        )

    def _tool_plugin_registry(
        self,
        workspace: GeneratedEngineeringWorkspace,
        *,
        execution_id: str,
    ) -> tuple[ToolPluginRegistry, ToolPluginEvidenceWriter]:
        authority = self._tool_plugin_authority()
        run_id = self._tool_plugin_run_id(execution_id)
        registry = ToolPluginRegistry(
            self.root / "tool-plugins",
            workspace.manifest.workspace_id,
            run_id,
            evidence_verifier=authority.verifier(),
        )
        writer = authority.writer(
            registry.root / "evidence",
            registry.workspace_id,
            registry.run_id,
        )
        return registry, writer

    def _restore_part_builder_plugin_binding(
        self,
        workspace: GeneratedEngineeringWorkspace,
        *,
        execution_id: str,
    ) -> _ToolPluginBinding | None:
        for checkpoint in reversed(workspace.checkpoints):
            repair_entry = checkpoint.cache_state.get(_REPAIR_CHECKPOINT_KEY)
            if (
                not isinstance(repair_entry, Mapping)
                or repair_entry.get("execution_id") != execution_id
            ):
                continue
            registrations = [
                registration
                for registration in checkpoint.plugin_registrations
                if registration.get("plugin_id") == _GENERATED_PART_BUILDER_PLUGIN_ID
            ]
            if not registrations:
                continue
            if len(registrations) != 1:
                raise GeneratedCadExecutionError(
                    "generated ToolPlugin checkpoint registration is ambiguous"
                )
            registration = registrations[0]
            manifest_digest = registration.get("content_hash")
            version = registration.get("version")
            sdk_version = registration.get("sdk_version")
            if (
                not isinstance(manifest_digest, str)
                or not _SHA256.fullmatch(manifest_digest)
                or version != _GENERATED_PART_BUILDER_PLUGIN_VERSION
                or sdk_version != TOOL_PLUGIN_SDK_VERSION
                or registration.get("scope") != "workspace"
            ):
                raise GeneratedCadExecutionError(
                    "generated ToolPlugin checkpoint registration is invalid"
                )
            manifest_artifact_id = _workspace_artifact_id(
                "plugin-manifest",
                manifest_digest,
            )
            if checkpoint.artifact_hashes.get(manifest_artifact_id) != manifest_digest:
                raise GeneratedCadExecutionError(
                    "generated ToolPlugin checkpoint lost its manifest binding"
                )
            plugin_hash = f"sha256:{manifest_digest}"
            registry, _writer = self._tool_plugin_registry(
                workspace,
                execution_id=execution_id,
            )
            try:
                resolved = registry.resolve(
                    _GENERATED_PART_BUILDER_PLUGIN_ID,
                    plugin_hash,
                )
            except ToolPluginError as exc:
                raise GeneratedCadExecutionError(
                    f"generated ToolPlugin checkpoint cannot be restored: {exc}"
                ) from exc
            if resolved.manifest.version != version or resolved.manifest.sdk_version != sdk_version:
                raise GeneratedCadExecutionError(
                    "generated ToolPlugin checkpoint differs from its registry"
                )
            return _ToolPluginBinding(
                plugin_id=resolved.manifest.plugin_id,
                plugin_hash=resolved.plugin_hash,
                version=resolved.manifest.version,
                sdk_version=resolved.manifest.sdk_version,
                manifest_artifact_id=manifest_artifact_id,
                manifest_artifact_hash=manifest_digest,
                run_id=registry.run_id,
            )
        return None

    def _prompt_snapshot(self) -> dict[str, object]:
        return {
            "schema": "lattice.generated-cad-prompt-snapshot/v1",
            "registry_sha256": self.prompt_registry.reference.removeprefix("sha256:"),
            "entries": [entry.to_mapping() for entry in self.prompt_registry.entries],
            "prompts": {
                entry.kind.value: self.prompt_registry.prompt_for(entry.kind)
                for entry in self.prompt_registry.entries
            },
        }

    @staticmethod
    def _part_builder_plugin_manifest(
        request: GeneratedCadRequest,
        *,
        source_bytes: bytes,
    ) -> ToolPluginManifest:
        source_digest = content_hash(source_bytes)
        parameters = request.to_part_brief(output_root=Path("runs")).parameters
        properties = {name: {"type": "number"} for name in sorted(parameters)}
        mapping: dict[str, object] = {
            "manifest_version": "1.0.0",
            "plugin_id": _GENERATED_PART_BUILDER_PLUGIN_ID,
            "version": _GENERATED_PART_BUILDER_PLUGIN_VERSION,
            "content_hash": "sha256:" + "0" * 64,
            "sdk_version": TOOL_PLUGIN_SDK_VERSION,
            "entry_points": {
                "build": f"{_GENERATED_PART_BUILDER_SOURCE_PATH}:build",
            },
            "input_schemas": {
                "build": {
                    "type": "object",
                    "properties": properties,
                    "required": sorted(properties),
                    "additionalProperties": False,
                },
            },
            "output_schemas": {
                "build": {
                    "type": "object",
                    "properties": {
                        "step_sha256": {"type": "string"},
                        "stl_sha256": {"type": "string"},
                    },
                    "required": ["step_sha256", "stl_sha256"],
                    "additionalProperties": True,
                },
            },
            "capabilities": ["cad.part_builder"],
            "permissions": [
                "workspace:read",
                "artifacts:write",
                "builds:write",
                "logs:write",
            ],
            "resources": {
                "wall_time_seconds": 300,
                "cpu_time_seconds": 300,
                "memory_bytes": 2 * 1024 * 1024 * 1024,
                "max_output_bytes": 64 * 1024 * 1024,
                "max_files": 128,
                "max_processes": 1,
            },
            "filesystem": {
                "read": [_GENERATED_PART_BUILDER_SOURCE_PATH],
                "write": [
                    "artifacts/generated-part/**",
                    "builds/generated-part/**",
                    "logs/plugins/**",
                ],
            },
            "network": {"required": False, "endpoints": []},
            "executables": [],
            "risks": [
                "Model-authored geometry executes only through the generated-CAD "
                "containment profile.",
            ],
            "determinism": {
                "deterministic": True,
                "seed_inputs": ["parameters"],
            },
            "artifact_types": ["step", "stl"],
            "tests": list(_TOOL_PLUGIN_MANIFEST_TESTS),
            "limitations": [
                "This governed adapter exposes only build(params) and cannot import "
                "other project-local modules.",
            ],
            "provenance": {
                "origin": "generated_project_local",
                "authoring_prompt": "lattice.generated-cad.capability-gap.v1",
                "source": f"request-sha256:{request.request_sha256}",
            },
            "source_hashes": {
                _GENERATED_PART_BUILDER_SOURCE_PATH: source_digest,
            },
        }
        mapping["content_hash"] = ToolPluginManifest.compute_content_hash(mapping)
        return ToolPluginManifest.from_mapping(mapping)

    def _accept_part_builder_plugin(
        self,
        workspace: GeneratedEngineeringWorkspace,
        *,
        request: GeneratedCadRequest,
        execution_id: str,
        candidate: _PreparedGeneratedCad,
        previous_binding: _ToolPluginBinding | None,
        cancelled: Any,
        deadline: float,
    ) -> _PreparedGeneratedCad:
        if candidate.source_path != _GENERATED_PART_BUILDER_SOURCE_PATH:
            raise GeneratedCadExecutionError(
                "generated ToolPlugin candidate uses an unapproved source path",
                model_usage=candidate.model_usage,
            )
        if cancelled is not None and cancelled.is_set():
            raise GeneratedCadExecutionError(
                "generated-CAD execution was canceled before ToolPlugin registration",
                model_usage=candidate.model_usage,
            )
        reproducibility = candidate.measured_facts.get("reproducibility")
        if (
            not isinstance(reproducibility, Mapping)
            or reproducibility.get("clean_execution_count") != 2
            or reproducibility.get("source_sha256") != candidate.source_sha256
            or reproducibility.get("step_sha256") != candidate.hashes["step"]
            or reproducibility.get("step_size_bytes") != candidate.sizes["step"]
            or reproducibility.get("stl_sha256") != candidate.hashes["stl"]
            or reproducibility.get("stl_size_bytes") != candidate.sizes["stl"]
        ):
            raise GeneratedCadExecutionError(
                "generated ToolPlugin candidate lacks exact reproducibility evidence",
                model_usage=candidate.model_usage,
            )
        solid_count = candidate.measured_facts.get("solid_count")
        if (
            isinstance(solid_count, bool)
            or not isinstance(solid_count, int)
            or not 1 <= solid_count <= MAX_GENERATED_CAD_BODIES
            or candidate.measured_facts.get("is_valid") is not True
        ):
            raise GeneratedCadExecutionError(
                "generated ToolPlugin acceptance omitted valid bounded CAD bodies",
                model_usage=candidate.model_usage,
            )
        capabilities = detect_capabilities()
        strong_plugin_containment = (
            capabilities.strong_generated_cad
            and capabilities.resource_limits
            and capabilities.network_enforced
            and capabilities.filesystem_write_enforced
            and capabilities.backend == candidate.containment_backend
        )
        if not strong_plugin_containment:
            raise GeneratedCadExecutionError(
                "generated ToolPlugin acceptance requires a matching live strong "
                "generated-CAD containment probe",
                model_usage=candidate.model_usage,
            )
        manifest = self._part_builder_plugin_manifest(
            request,
            source_bytes=candidate.source_bytes,
        )
        registry, writer = self._tool_plugin_registry(
            workspace,
            execution_id=execution_id,
        )
        try:
            proposed = registry.propose(
                manifest,
                {_GENERATED_PART_BUILDER_SOURCE_PATH: candidate.source_bytes},
            )
            if proposed.state is ToolPluginState.PROPOSED:
                validate_source(
                    candidate.source_bytes.decode("utf-8"),
                    policy="untrusted_recipe",
                )
                evidence: dict[str, str] = {}
                source_policy = writer.record_source_policy(
                    proposed,
                    exit_code=0,
                    checks_run=writer.expected_checks(proposed, "source_policy"),
                )
                evidence["source_policy"] = source_policy.record_id
                predecessor_id = source_policy.record_id
                for stage in (
                    "compile",
                    "adversarial_tests",
                    "acceptance_tests",
                ):
                    observed = writer.record_contained_run(
                        proposed,
                        stage,
                        predecessor_id=predecessor_id,
                        containment_backend=candidate.containment_backend,
                        strong_untrusted=strong_plugin_containment,
                        exit_code=0,
                        timed_out=False,
                        checks_run=writer.expected_checks(proposed, stage),
                    )
                    evidence[stage] = observed.record_id
                    predecessor_id = observed.record_id
                accepted = registry.accept(manifest.content_hash, evidence)
                if accepted.state is not ToolPluginState.ACCEPTED_PROJECT:
                    raise ToolPluginError(
                        "generated part-builder ToolPlugin did not pass acceptance"
                    )
            elif proposed.state is not ToolPluginState.ACCEPTED_PROJECT:
                raise ToolPluginError(
                    "generated part-builder ToolPlugin is not accepted in this run"
                )
            resolved = registry.resolve(
                manifest.plugin_id,
                manifest.content_hash,
            )
            if resolved.plugin_hash != manifest.content_hash:
                raise ToolPluginError(
                    "generated part-builder ToolPlugin resolution changed identity"
                )
        except (SourcePolicyError, ToolPluginError, UnicodeDecodeError) as exc:
            raise GeneratedCadExecutionError(
                "generated part-builder ToolPlugin registration failed: "
                f"{type(exc).__name__}: {str(exc)[:1_000]}",
                model_usage=candidate.model_usage,
            ) from exc

        manifest_mapping = manifest.to_mapping()
        manifest_body = {
            key: value for key, value in manifest_mapping.items() if key != "content_hash"
        }
        manifest_digest = manifest.content_hash.removeprefix("sha256:")
        manifest_artifact_id = _workspace_artifact_id(
            "plugin-manifest",
            manifest_digest,
        )
        try:
            manifest_artifact = workspace.record_artifact(
                manifest_artifact_id,
                canonical_json_bytes(manifest_body),
                artifact_type="project-plugin-manifest",
                media_type="application/json",
                metadata={
                    "plugin_hash": manifest.content_hash,
                    "scope": "workspace",
                },
            )
        except WorkspaceError as exc:
            raise GeneratedCadExecutionError(
                f"generated ToolPlugin manifest could not be persisted: {exc}",
                model_usage=candidate.model_usage,
            ) from exc
        if manifest_artifact.sha256 != manifest_digest:
            raise GeneratedCadExecutionError(
                "generated ToolPlugin manifest artifact lost its content binding",
                model_usage=candidate.model_usage,
            )
        binding = _ToolPluginBinding(
            plugin_id=manifest.plugin_id,
            plugin_hash=manifest.content_hash,
            version=manifest.version,
            sdk_version=manifest.sdk_version,
            manifest_artifact_id=manifest_artifact.artifact_id,
            manifest_artifact_hash=manifest_artifact.sha256,
            run_id=registry.run_id,
        )

        post_registration_rebuild = self._rebuild_proof(
            construction_record=candidate.construction_record,
            source=candidate.source_bytes.decode("utf-8"),
            expected_step_path=candidate.paths["step"],
            expected_step_sha256=candidate.hashes["step"],
            expected_step_size=candidate.sizes["step"],
            expected_stl_sha256=candidate.hashes["stl"],
            expected_stl_size=candidate.sizes["stl"],
            cancelled=cancelled,
            deadline=deadline,
            model_usage=candidate.model_usage,
        )
        if previous_binding is not None and previous_binding.plugin_hash != binding.plugin_hash:
            try:
                registry.supersede(
                    previous_binding.plugin_hash,
                    binding.plugin_hash,
                )
            except ToolPluginError as exc:
                raise GeneratedCadExecutionError(
                    f"generated ToolPlugin supersession failed: {exc}",
                    model_usage=candidate.model_usage,
                ) from exc
        measured_facts = dict(candidate.measured_facts)
        measured_facts["tool_plugin"] = {
            "plugin_id": binding.plugin_id,
            "plugin_hash": binding.plugin_hash,
            "run_id": binding.run_id,
            "scope": "workspace",
        }
        measured_facts["plugin_post_registration_rebuild"] = post_registration_rebuild
        return replace(
            candidate,
            measured_facts=measured_facts,
            plugin_binding=binding,
        )

    def _workspace_controls(
        self,
    ) -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
        toolchain: dict[str, object] = {
            "schema": "lattice.generated-cad-toolchain/v1",
            "cad_runner_contract": "generated_cad",
            "containment_profile": "generated_cad",
            "network_policy": "disabled",
            "source_policy": "untrusted_recipe",
            "workspace_version": "1.0.0",
        }
        prompt_versions = self._prompt_snapshot()
        model_routes: dict[str, object] = {
            "schema": "lattice.generated-cad-model-routes/v1",
            "engineering_author": {
                "model": authoring_model_id(),
                "provider": resolved_authoring_provider(),
                "thinking": resolved_authoring_thinking(),
            },
        }
        return toolchain, prompt_versions, model_routes

    @staticmethod
    def _canonical_state_for_request(
        request: GeneratedCadRequest,
        material_provenance: Sequence[Mapping[str, Any]] = (),
    ) -> UniversalProjectState:
        normalized_parameters: dict[str, dict[str, object]] = {}
        if request.overall_size_mm is not None:
            normalized_parameters = {
                f"overall_{axis}_mm": {
                    "source_value": value,
                    "unit": "mm",
                    "value_si": value / 1_000.0,
                }
                for axis, value in zip(
                    ("x", "y", "z"),
                    request.overall_size_mm,
                    strict=True,
                )
            }
        state = UniversalPlanner().plan(
            request.brief,
            use_model=_planner_uses_model(),
            normalized_parameters=normalized_parameters,
        )
        if not material_provenance:
            return state

        # Allocation features already carry the host measurement that proves them.
        # Add those typed nominations to the canonical state instead of asking the
        # prose planner to classify the feature name again. The existing provenance
        # channel is intentionally shared with material declarations: one structured
        # record reaches this state, then the normal publication consumer below holds
        # its path, value, and comparison against measured facts.
        feature_records: list[RequirementRecord] = []
        try:
            from design_planner.typed_requirements import MEASUREMENTS_BY_NAME
        except ImportError as exc:  # pragma: no cover - package is a runtime dependency
            raise GeneratedCadExecutionError(
                "allocated feature measurements require the typed measurement catalogue"
            ) from exc
        for record_index, record in enumerate(material_provenance):
            if not isinstance(record, Mapping):
                raise GeneratedCadExecutionError("allocation provenance record is not a mapping")
            raw_features = record.get("features", ())
            if raw_features is None:
                raw_features = ()
            if isinstance(raw_features, (str, bytes, bytearray)) or not isinstance(
                raw_features, Sequence
            ):
                raise GeneratedCadExecutionError("allocated feature records are not a sequence")
            for feature_index, feature in enumerate(raw_features):
                if not isinstance(feature, Mapping):
                    raise GeneratedCadExecutionError("allocated feature is not a mapping")
                measurement_name = str(feature.get("measurement") or "")
                measurement = MEASUREMENTS_BY_NAME.get(measurement_name)
                value = feature.get("value")
                comparison = str(feature.get("comparison") or "equals")
                if (
                    measurement is None
                    or isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                    or comparison not in {"equals", "at_least", "at_most"}
                ):
                    raise GeneratedCadExecutionError(
                        "allocated feature record contains an invalid measurement nomination"
                    )
                threshold: dict[str, Any] = {
                    "kind": (
                        "feature_count"
                        if measurement.unit == "count"
                        else "feature_dimension"
                    ),
                    "measurement": measurement.name,
                    "path": measurement.path,
                    "unit": measurement.unit,
                    "value": float(value),
                    "comparison": comparison,
                }
                feature_name = str(feature.get("name") or "").strip()
                if not feature_name:
                    raise GeneratedCadExecutionError("allocated feature record has no name")
                feature_digest = hashlib.sha256(
                    _canonical(
                        {
                            "request_sha256": request.request_sha256,
                            "record_index": record_index,
                            "feature_index": feature_index,
                            "name": feature_name,
                            "threshold": threshold,
                        }
                    )
                ).hexdigest()
                # AN INVENTED FACT MUST NOT BECOME AN OBLIGATION.
                #
                # P1.4 settled this for material: an unspecified material is omitted
                # from the brief rather than invented, "so no obligation is
                # manufactured about a fact the system made up". The same rule applies
                # to a feature the allocator ASSUMED.
                #
                # Measured on bench-e2, enclosure/front-panel: the user asked for "a
                # front panel with a rectangular display cutout" and said nothing about
                # mounting holes. The allocator assumed "4 corner holes for panel
                # mounting screws" with basis "assumed". The model built 5 holes -- the
                # cutout plus the four corners, the correct reading -- and the part was
                # refused "nominated hole_count: measured 5 against 4". A
                # geometry-correct part lost publication to a host invention.
                #
                # The record is KEPT, so the assumption stays visible in canonical
                # state; only its MANDATORY flag is dropped, which is precisely the
                # field that means "obligation". Every gate filters on `mandatory`, so
                # an assumed feature now raises none.
                #
                # The author is unaffected: `_host_design_context` reads the structured
                # provenance directly, not these records, and deliberately omits basis
                # so the author is told to build the feature without being told it was
                # a guess. So the reason AllocatedFeature exists -- unstated internals
                # get invented by the author, measured as gears with bores of 20, 20,
                # 28 and 100 mm -- still holds.
                #
                # ACCEPTED TRADE, stated rather than hidden: nothing now CHECKS an
                # assumed feature was built. That is the correct side of the trade,
                # because enforcing a guess refuses correct parts, and 22 of 62
                # allocated features in that run carried basis "assumed".
                feature_records.append(
                    RequirementRecord(
                        id=f"allocated-feature-{feature_digest[:32]}",
                        original_wording=feature_name,
                        normalized_wording=feature_name,
                        requirement_type="allocated_feature",
                        mandatory=str(feature.get("basis") or "").strip() != "assumed",
                        source_classification=FactClassification.USER_REQUIREMENT,
                        verification_method="typed requirement measurement",
                        acceptance_threshold=threshold,
                        provenance=(
                            state.spec.requirements[0].provenance
                            if state.spec.requirements
                            else Provenance(
                                classification=FactClassification.USER_REQUIREMENT,
                                actor="lattice-allocation",
                                created_at="1970-01-01T00:00:00Z",
                                rationale_summary=(
                                    "Allocated feature carried through structured provenance."
                                ),
                            )
                        ),
                    )
                )
        for record_index, record in enumerate(material_provenance):
            if not isinstance(record, Mapping):
                raise GeneratedCadExecutionError("allocation provenance record is not a mapping")
            raw_constraints = record.get("host_constraints", ())
            if raw_constraints is None:
                raw_constraints = ()
            if isinstance(raw_constraints, (str, bytes, bytearray)) or not isinstance(
                raw_constraints, Sequence
            ):
                raise GeneratedCadExecutionError("host constraint records are not a sequence")
            for constraint_index, constraint in enumerate(raw_constraints):
                if not isinstance(constraint, Mapping):
                    raise GeneratedCadExecutionError("host constraint is not a mapping")
                measurement_name = str(constraint.get("measurement") or "")
                measurement = MEASUREMENTS_BY_NAME.get(measurement_name)
                value = constraint.get("value")
                comparison = str(constraint.get("comparison") or "equals")
                if (
                    measurement is None
                    or isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                    or comparison not in {"equals", "at_least", "at_most"}
                ):
                    raise GeneratedCadExecutionError(
                        "host constraint contains an invalid measurement nomination"
                    )
                threshold: dict[str, Any] = {
                    "kind": (
                        "feature_count"
                        if measurement.unit == "count"
                        else "feature_dimension"
                    ),
                    "measurement": measurement.name,
                    "path": measurement.path,
                    "unit": measurement.unit,
                    "value": float(value),
                    "comparison": comparison,
                }
                constraint_name = str(constraint.get("name") or "").strip()
                if not constraint_name:
                    raise GeneratedCadExecutionError("host constraint has no name")
                # FAIL CLOSED ON AN UNKNOWN BASIS.
                #
                # The allocator sets `basis` deliberately and documents why it
                # matters: "a policy default may gate publication, where an
                # assumption may not" (dimensional_allocation.py). Measured
                # 2026-08-02, this reader accepted "policy_default", "assumed" and
                # the literal string "total nonsense" identically, producing a
                # byte-identical requirement record from all three, because the
                # field is read off the mapping and never written anywhere.
                #
                # Validating it is the part with a demonstrated failure. Carrying it
                # onto the record is deliberately NOT done here:
                # `source_classification` is written in five places and read in
                # none, so deriving it from the basis would change no decision, and
                # this repo has been bitten repeatedly by machinery with no caller.
                constraint_basis = str(constraint.get("basis") or "").strip()
                if constraint_basis and constraint_basis not in _HOST_CONSTRAINT_BASES:
                    raise GeneratedCadExecutionError(
                        "host constraint declares an unrecognised basis: "
                        f"{constraint_basis!r}"
                    )
                constraint_digest = hashlib.sha256(
                    _canonical(
                        {
                            "request_sha256": request.request_sha256,
                            "record_index": record_index,
                            "constraint_index": constraint_index,
                            "name": constraint_name,
                            "threshold": threshold,
                        }
                    )
                ).hexdigest()
                feature_records.append(
                    RequirementRecord(
                        id=f"host-constraint-{constraint_digest[:32]}",
                        original_wording=constraint_name,
                        normalized_wording=constraint_name,
                        requirement_type="host_constraint",
                        mandatory=True,
                        source_classification=FactClassification.USER_REQUIREMENT,
                        verification_method="typed requirement measurement",
                        acceptance_threshold=threshold,
                        provenance=(
                            state.spec.requirements[0].provenance
                            if state.spec.requirements
                            else Provenance(
                                classification=FactClassification.USER_REQUIREMENT,
                                actor="lattice-allocation",
                                created_at="1970-01-01T00:00:00Z",
                                rationale_summary=(
                                    "Host constraint carried through structured provenance."
                                ),
                            )
                        ),
                    )
                )
        if feature_records:
            # EVERY MANDATORY REQUIREMENT NEEDS A CRITERION OR IT CANNOT BE CREDITED.
            #
            # Measured 2026-08-02: each user_intent requirement carries exactly one
            # canonical verification criterion; allocated_feature and host_constraint
            # requirements carried none, because this block appended to
            # `requirements` and never to `verification_criteria`. A credit-bearing
            # rule requires a criterion -- publication raises
            # "publishable requirement lacks a canonical verification criterion" and
            # the workspace reports `requirement-binding-incomplete:<id>:criterion-ids`
            # -- so an allocation-minted requirement could never be credited however
            # well the part was built.
            #
            # That is only reachable under `strict_bindings`, which is on for the
            # VERIFIED statuses. A part whose nominated measurement was INAPPLICABLE
            # is forced to PRELIMINARY and never demands the criterion, which is why
            # this stayed hidden. A part whose measurements all PASS is the case that
            # hits it -- the success case the allocation channel exists to produce.
            #
            # The bindings are copied from the first existing criterion rather than
            # invented: an allocated feature belongs to the same part and the same
            # design nodes, and re-deriving that association here would be a second
            # copy of a fact the planner already established.
            criterion_template = (
                state.spec.verification_criteria[0]
                if state.spec.verification_criteria
                else None
            )
            minted_criteria = [
                VerificationCriterionRecord(
                    id=(
                        "criterion-"
                        + hashlib.sha256(
                            _canonical(
                                {
                                    "criterion_for": feature_record.id,
                                    "request_sha256": request.request_sha256,
                                }
                            )
                        ).hexdigest()[:32]
                    ),
                    requirement_id=feature_record.id,
                    allocated_node_ids=(
                        list(criterion_template.allocated_node_ids)
                        if criterion_template is not None
                        else []
                    ),
                    verification_task_id=(
                        criterion_template.verification_task_id
                        if criterion_template is not None
                        else "task-allocated-requirement"
                    ),
                    method="evidence review",
                    pass_fail_criteria={"rule": "explicit passing evidence required"},
                    invalidating_node_ids=(
                        list(criterion_template.invalidating_node_ids)
                        if criterion_template is not None
                        else []
                    ),
                    mandatory=True,
                )
                for feature_record in feature_records
            ]
            spec = state.spec.model_copy(
                update={
                    "requirements": [*state.spec.requirements, *feature_records],
                    "verification_criteria": [
                        *state.spec.verification_criteria,
                        *minted_criteria,
                    ],
                }
            )
            state = UniversalProjectState.seal(
                id=state.id,
                spec=spec,
                graph=state.graph,
                engineering_program=state.engineering_program,
                revision_history=state.revision_history,
            )
        # A plan with no mandatory requirements is legal -- the planner emits one
        # for a brief that states nothing decidable -- so indexing [0] here is a
        # crash waiting for that case rather than a safe assumption. Borrow the
        # provenance of the first requirement when there is one; otherwise leave
        # the material records to carry the planner's own provenance shape.
        if not state.spec.requirements:
            return state
        provenance = state.spec.requirements[0].provenance
        materials = [
            MaterialProcessRecord(
                id=f"material-process-{index}",
                scope_node_ids=[],
                material_family=str(record.get("material", "")) or None,
                manufacturing_process=record.get("manufacturing_process"),
                material_basis=record.get("material_basis"),
                provenance=provenance,
            )
            for index, record in enumerate(material_provenance)
            if isinstance(record, Mapping) and record.get("material")
        ]
        if not materials:
            return state
        spec = state.spec.model_copy(
            update={"materials_and_processes": materials}
        )
        return UniversalProjectState.seal(
            id=state.id,
            spec=spec,
            graph=state.graph,
            engineering_program=state.engineering_program,
            revision_history=state.revision_history,
        )

    @classmethod
    def _identity_checks(
        cls,
        request: GeneratedCadRequest,
        state: UniversalProjectState,
    ) -> tuple[tuple[CheckRequirement, ...], tuple[CheckRequirement, ...]]:
        """The checks folded into the artifact reuse identity.

        Extracted so a test can observe WHICH checks the identity covers. Asserting only
        that the digest moves when the state changes proves nothing: the requirement
        records are themselves hashed, so editing a record to remove its nomination moves
        the digest whether or not the derived check set was ever consulted. That test
        passes for the wrong reason, and did.
        """

        return _generated_verification_requirements(
            request.brief,
            nominated_measurements=cls._nominated_measurements_for_state(state),
        )

    @staticmethod
    def _nominated_measurements_for_state(
        state: UniversalProjectState,
    ) -> tuple[str, ...]:
        """The measurement paths this design's requirements nominate.

        ONE DERIVATION, READ TWICE. `_requirement_set_sha256` folds the derived checks
        into the artifact reuse identity and `_verify_and_publish` schedules them. If
        those two computed nominations separately they would drift, and a part would hash
        as one thing while being measured as another -- the defect class behind eight
        findings in this session, and the reason the previous attempt at this change was
        reverted after breaking all 11 quadcopter parts.

        Scoped to mandatory records because that is the scope the identity already uses
        (`_canonical_requirement_ids`) and the scope the verdicts already use
        (`_nominated_measurement_verdicts`). A requirement raising no publication
        obligation must not enlarge the check set, or the identity would cover checks no
        verdict will ever consult. Measured across the 198 persisted design states
        carrying a hole-pattern nomination, 161 sit on mandatory records and 42 do not.

        Sorted and deduplicated because the result reaches a hash: a derivation whose
        order followed record order would give one design two identities.
        """

        nominated: set[str] = set()
        for record in state.spec.requirements:
            if not record.mandatory:
                continue
            threshold = record.acceptance_threshold
            if not isinstance(threshold, Mapping):
                continue
            path = threshold.get("path")
            if isinstance(path, str) and path.strip():
                nominated.add(path.strip())
        return tuple(sorted(nominated))

    @staticmethod
    def _canonical_requirement_ids(
        state: UniversalProjectState,
    ) -> tuple[str, ...]:
        requirement_ids = tuple(record.id for record in state.spec.requirements if record.mandatory)
        if (
            not requirement_ids
            or len(requirement_ids) > 64
            or len(set(requirement_ids)) != len(requirement_ids)
        ):
            raise GeneratedCadExecutionError("canonical generated-CAD requirements are invalid")
        return requirement_ids

    @classmethod
    def _requirement_set_sha256(
        cls,
        request: GeneratedCadRequest,
        state: UniversalProjectState | None = None,
    ) -> str:
        """Hash the exact stable requirement/parameter set used for certification."""

        # Callers that already derived the canonical state must reuse it. The
        # fallback preserves direct callers that have no state available.
        if state is None:
            state = cls._canonical_state_for_request(request)

        def stable_record(
            value: object,
            *,
            strip_planner_revision: bool = False,
        ) -> dict[str, object]:
            dumped = value.model_dump(mode="json")  # type: ignore[attr-defined]
            if not isinstance(dumped, dict):
                raise GeneratedCadExecutionError(
                    "canonical generated-CAD requirement identity is invalid"
                )
            # Planner provenance and the parameter source revision contain a
            # creation timestamp. They prove where the plan came from but do
            # not determine geometry or obligations; retaining either would
            # turn every lookup into a miss. The parameter values and units
            # themselves remain in the identity below.
            dumped.pop("provenance", None)
            if strip_planner_revision and str(dumped.get("source_reference", "")).startswith(
                "revision-"
            ):
                dumped.pop("source_reference", None)
            return dumped

        required_checks, structural_checks = cls._identity_checks(request, state)
        identity = {
            "artifact_checks": [
                {
                    "check_id": check.check_id,
                    "expected": dict(check.expected),
                    "kind": check.kind,
                }
                for check in (*required_checks, *structural_checks)
            ],
            "contract_versions": {
                "artifact": GENERATED_CAD_ARTIFACT_CONTRACT_VERSION,
                "request": GENERATED_CAD_CONTRACT_VERSION,
            },
            "parameters": [
                stable_record(record, strip_planner_revision=True)
                for record in state.spec.parameters
            ],
            "requirements": [
                stable_record(record) for record in state.spec.requirements if record.mandatory
            ],
            "verification_criteria": [
                stable_record(record)
                for record in state.spec.verification_criteria
                if record.mandatory
            ],
            "visual_feature_ids": list(_requested_visual_feature_ids(request.brief)),
        }
        return hashlib.sha256(_canonical(identity)).hexdigest()

    @classmethod
    def _design_state_for(
        cls,
        request: GeneratedCadRequest,
        state: UniversalProjectState,
    ) -> dict[str, object]:
        criteria_by_requirement: dict[str, list[object]] = {}
        for criterion in state.spec.verification_criteria:
            if criterion.mandatory:
                criteria_by_requirement.setdefault(
                    criterion.requirement_id,
                    [],
                ).append(criterion)
        requirements: list[dict[str, object]] = []
        claim_coverage = _QuantitativeClaimCoverage.available_for_brief(request.brief)
        for index, record in enumerate(state.spec.requirements):
            requirement_scope = _GeneratedRequirementScope.from_brief(
                record.original_wording,
                complete_brief=False,
            )
            verification = _generated_requirement_verification(
                record,
                declaration_context=request.brief,
                calculation_inputs=_calculation_inputs_for_requirement(record, state),
                claim_coverage=claim_coverage,
            )
            criteria = tuple(
                sorted(
                    criteria_by_requirement.get(record.id, ()),
                    key=lambda item: item.id,
                )
            )
            requirement_definition_hash = hashlib.sha256(
                _canonical(record.model_dump(mode="json"))
            ).hexdigest()
            criterion_definition_hashes = tuple(
                hashlib.sha256(_canonical(criterion.model_dump(mode="json"))).hexdigest()
                for criterion in criteria
            )
            projected: dict[str, object] = {
                "canonical_record": record.model_dump(mode="json"),
                "evidence_rule": {
                    "accepted_evidence_types": (
                        [] if verification.evidence_type is None else [verification.evidence_type]
                    ),
                    "accepted_methods": (
                        []
                        if verification.evidence_type is None
                        else [verification.verification_method]
                    ),
                    "allow_human_review": False,
                    "mandatory": record.mandatory,
                    "required_configuration_ids": [],
                    "required_criterion_ids": [criterion.id for criterion in criteria],
                    "required_input_hashes": [
                        requirement_definition_hash,
                        *criterion_definition_hashes,
                    ],
                },
                "id": record.id,
                "priority": "mandatory" if record.mandatory else "optional",
                "proof_obligations": requirement_scope.to_mapping(),
                "request_sha256": request.request_sha256,
                "source": "canonical_universal_project_state",
                "statement": record.original_wording,
                "verification": verification.to_mapping(),
                "verification_method": verification.verification_method,
            }
            if index == 0 and request.overall_size_mm is not None:
                projected["structured"] = {
                    "kind": "overall_envelope",
                    "size_mm": list(request.overall_size_mm),
                    "tolerance_mm": request.tolerance_mm,
                }
            requirements.append(projected)
        parameters = [
            {
                "canonical_record": record.model_dump(mode="json"),
                "id": record.id,
                "name": record.symbol,
                "unit": record.original_units or record.canonical_units,
                "value": record.canonical_value,
            }
            for record in state.spec.parameters
        ]
        design_state: dict[str, object] = {
            "canonical_graph_hash": state.graph.canonical_hash(),
            "canonical_state_hash": state.state_hash,
            "configurations": [],
            "design_graph": state.graph.model_dump(mode="json"),
            "parameters": parameters,
            "request_sha256": request.request_sha256,
            "requirements": requirements,
            "schema": "lattice.generated-cad-design-state/v2",
            "universal_project_state": state.model_dump(mode="json"),
        }
        cls._canonical_requirement_ids(state)
        return design_state

    @classmethod
    def _validated_canonical_state(
        cls,
        request: GeneratedCadRequest,
        design_state: Mapping[str, object],
    ) -> UniversalProjectState:
        required = {
            "canonical_graph_hash",
            "canonical_state_hash",
            "configurations",
            "design_graph",
            "parameters",
            "request_sha256",
            "requirements",
            "schema",
            "universal_project_state",
        }
        if not isinstance(design_state, Mapping) or set(design_state) != required:
            raise GeneratedCadExecutionError(
                "persisted canonical generated-CAD design state is invalid"
            )
        try:
            state = UniversalProjectState.model_validate(design_state["universal_project_state"])
        except (TypeError, ValueError) as exc:
            raise GeneratedCadExecutionError(
                "persisted universal project state failed validation"
            ) from exc
        if (
            design_state.get("schema") != "lattice.generated-cad-design-state/v2"
            or design_state.get("request_sha256") != request.request_sha256
            or state.spec.original_user_request != request.brief
            or state.spec.input_hashes != [design_content_sha256(request.brief)]
            or design_state != cls._design_state_for(request, state)
        ):
            raise GeneratedCadExecutionError(
                "persisted universal project state is incompatible with the request"
            )
        return state

    def _workspace_for(
        self,
        request: GeneratedCadRequest,
        *,
        generation: str,
    ) -> GeneratedEngineeringWorkspace:
        seed = self._workspace_key(
            request,
            generation=generation,
            structured_provenance=self.material_provenance,
        )
        workspace_id = f"workspace-generated-{seed[:24]}"
        root = self.root / "workspaces" / workspace_id
        expected_controls = self._workspace_controls()
        if root.exists():
            workspace = GeneratedEngineeringWorkspace.open(root)
            manifest = workspace.manifest
            state = self._validated_canonical_state(
                request,
                manifest.design_state,
            )
            if (
                manifest.workspace_id != workspace_id
                or manifest.project_id != state.spec.project_id
                or manifest.toolchain != expected_controls[0]
                or manifest.prompt_versions != expected_controls[1]
                or manifest.model_routes != expected_controls[2]
            ):
                raise GeneratedCadExecutionError(
                    "persisted generated-engineering workspace identity is incompatible"
                )
            return workspace
        state = self._canonical_state_for_request(request, self.material_provenance)
        design_state = self._design_state_for(request, state)
        try:
            return GeneratedEngineeringWorkspace.create(
                root,
                workspace_id=workspace_id,
                project_id=state.spec.project_id,
                design_state=design_state,
                toolchain=expected_controls[0],
                prompt_versions=expected_controls[1],
                model_routes=expected_controls[2],
            )
        except WorkspaceError as exc:
            raise GeneratedCadExecutionError(
                f"generated-engineering workspace could not be created: {exc}"
            ) from exc

    @staticmethod
    def _new_repair_state(
        workspace: GeneratedEngineeringWorkspace,
        *,
        requirement_ids: tuple[str, ...],
    ) -> RepairStateMachine:
        accepted_files = workspace.source_files()
        accepted_requirements = (
            frozenset(requirement_ids)
            if workspace.accepted_source_revision is not None
            else frozenset()
        )
        return RepairStateMachine(
            accepted_revision_hash=file_map_hash(accepted_files),
            passing_requirement_ids=accepted_requirements,
            allowed_edit_scope=("source",),
            budget=RepairBudget(
                max_model_calls=MAX_GENERATED_CAD_REPAIR_MODEL_CALLS,
                max_tokens=(
                    MAX_GENERATED_CAD_REPAIR_MODEL_CALLS * GENERATED_CAD_REPAIR_TOKEN_RESERVATION
                ),
                max_attempts=MAX_GENERATED_CAD_REPAIR_MODEL_CALLS,
                per_prompt_attempts={
                    kind: MAX_GENERATED_CAD_REPAIR_MODEL_CALLS for kind in RepairPromptKind
                },
            ),
        )

    @staticmethod
    def _write_repair_checkpoint(
        workspace: GeneratedEngineeringWorkspace,
        *,
        repair_state: RepairStateMachine,
        requirement_ids: tuple[str, ...],
        request: GeneratedCadRequest,
        execution_id: str,
        phase: str,
        source_revision_id: str | None,
        completed_nodes: tuple[str, ...] = (),
        pending_nodes: tuple[str, ...] = (),
        blocked_nodes: tuple[str, ...] = (),
        diagnostics: tuple[str, ...] = (),
        artifact_hashes: Mapping[str, str] | None = None,
        plugin_binding: _ToolPluginBinding | None = None,
        result: Mapping[str, Any] | None = None,
        cancelled: bool = False,
    ) -> CheckpointRecord:
        remaining_budgets = {
            "attempts": max(
                0,
                repair_state.budget.max_attempts - repair_state.budget.attempts_used,
            ),
            "model-calls": max(
                0,
                repair_state.budget.max_model_calls - repair_state.budget.model_calls_used,
            ),
            "tokens": max(
                0,
                repair_state.budget.max_tokens
                - repair_state.budget.tokens_used
                - repair_state.budget.tokens_reserved,
            ),
        }
        cache_entry: dict[str, Any] = {
            "execution_id": execution_id,
            "phase": phase,
            "repair_state": repair_state.to_checkpoint_payload(),
            "request_sha256": request.request_sha256,
        }
        if result is not None:
            cache_entry["result"] = dict(result)
        return workspace.write_checkpoint(
            CheckpointRecord(
                completed_nodes=completed_nodes,
                source_revision_id=source_revision_id,
                artifact_hashes=dict(artifact_hashes or {}),
                cache_state={_REPAIR_CHECKPOINT_KEY: cache_entry},
                pending_nodes=pending_nodes,
                blocked_nodes=blocked_nodes,
                open_diagnostics=diagnostics,
                remaining_budgets=remaining_budgets,
                requirement_status={
                    requirement_id: (
                        "pass"
                        if requirement_id in repair_state.passing_requirement_ids
                        else "unverified"
                    )
                    for requirement_id in requirement_ids
                },
                plugin_registrations=(
                    () if plugin_binding is None else (plugin_binding.checkpoint_registration(),)
                ),
                cancelled=cancelled,
            )
        )

    def _repair_state_for(
        self,
        workspace: GeneratedEngineeringWorkspace,
        *,
        request: GeneratedCadRequest,
        execution_id: str,
        requirement_ids: tuple[str, ...],
    ) -> RepairStateMachine:
        matches: list[tuple[str, Mapping[str, Any]]] = []
        for checkpoint in workspace.checkpoints:
            raw = checkpoint.cache_state.get(_REPAIR_CHECKPOINT_KEY)
            if not isinstance(raw, Mapping):
                continue
            # A workspace legitimately retains checkpoints from earlier
            # executions and earlier requests.  Those are not this execution's
            # state and must be skipped, not treated as corruption: raising here
            # made every repair attempt after the first fail on the preceding
            # attempt's own checkpoint.  Structural validation below still fails
            # closed, but only for checkpoints that claim to be ours.
            if (
                raw.get("execution_id") != execution_id
                or raw.get("request_sha256") != request.request_sha256
            ):
                continue
            if (
                set(raw)
                - {
                    "execution_id",
                    "phase",
                    "repair_state",
                    "request_sha256",
                    "result",
                }
                or not isinstance(raw.get("phase"), str)
                or not isinstance(raw.get("repair_state"), Mapping)
                or checkpoint.timestamp is None
            ):
                raise GeneratedCadExecutionError("generated-CAD repair checkpoint is invalid")
            matches.append((checkpoint.timestamp, raw))
        if not matches:
            return self._new_repair_state(
                workspace,
                requirement_ids=requirement_ids,
            )
        _, latest = max(matches, key=lambda item: item[0])
        try:
            state = RepairStateMachine.from_checkpoint_payload(latest["repair_state"])
        except (TypeError, ValueError) as exc:
            raise GeneratedCadExecutionError(
                "generated-CAD repair checkpoint failed strict restoration"
            ) from exc
        tainted = [
            item for item in state.attempt_reservations if item.completed and item.usage_tainted
        ]
        if tainted:
            raise GeneratedCadExecutionError(
                "generated-CAD repair checkpoint contains indeterminate model usage",
                model_usage_tainted=True,
            )
        if state.outstanding_reservations:
            for reservation in state.outstanding_reservations:
                state.reconcile_attempt(
                    reservation.reservation_id,
                    tokens_used=None,
                )
            self._write_repair_checkpoint(
                workspace,
                repair_state=state,
                requirement_ids=requirement_ids,
                request=request,
                execution_id=execution_id,
                phase="interrupted-provider-call",
                source_revision_id=workspace.accepted_source_revision,
                blocked_nodes=("author-generated-source",),
                diagnostics=("indeterminate-provider-usage",),
            )
            raise GeneratedCadExecutionError(
                "generated-CAD restart found an interrupted provider call; "
                "its exact model usage is indeterminate",
                model_usage_tainted=True,
            )
        return state

    @staticmethod
    def _workspace_key(
        request: GeneratedCadRequest,
        *,
        generation: str,
        structured_provenance: Sequence[Mapping[str, Any]] = (),
    ) -> str:
        return hashlib.sha256(
            _canonical(
                {
                    "contract_version": GENERATED_CAD_CONTRACT_VERSION,
                    "generation": generation,
                    "request_sha256": request.request_sha256,
                    # Allocated features arrive outside GeneratedCadRequest, but
                    # they change canonical requirements and therefore workspace
                    # behaviour. Include this existing structured channel in the
                    # per-generation identity so distinct allocations never share
                    # one workspace merely because their prose is identical.
                    "structured_provenance": list(structured_provenance),
                }
            )
        ).hexdigest()

    @contextmanager
    def _workspace_execution_lock(
        self,
        request: GeneratedCadRequest,
        *,
        generation: str,
        cancelled: Any,
        deadline: float,
    ) -> Iterator[None]:
        if fcntl is None:
            raise GeneratedCadExecutionError(
                "generated-engineering workspace locking is unavailable"
            )
        lock_root = self.root / ".workspace-locks"
        if lock_root.exists() and lock_root.is_symlink():
            raise GeneratedCadExecutionError("generated-engineering workspace lock root is invalid")
        lock_root.mkdir(mode=0o700, exist_ok=True)
        lock_path = lock_root / (
            self._workspace_key(
                request,
                generation=generation,
                structured_provenance=self.material_provenance,
            )
            + ".lock"
        )
        flags = os.O_CREAT | os.O_RDWR
        flags |= getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(lock_path, flags, 0o600)
        except OSError as exc:
            raise GeneratedCadExecutionError(
                "generated-engineering workspace lock is unavailable"
            ) from exc
        acquired = False
        try:
            descriptor_stat = os.fstat(descriptor)
            if not stat.S_ISREG(descriptor_stat.st_mode) or descriptor_stat.st_nlink != 1:
                raise GeneratedCadExecutionError("generated-engineering workspace lock is invalid")
            while not acquired:
                if cancelled is not None and cancelled.is_set():
                    raise GeneratedCadExecutionError(
                        "generated-CAD execution was canceled while awaiting its workspace"
                    )
                if time.monotonic() >= deadline:
                    raise GeneratedCadExecutionError(
                        "generated-CAD deadline elapsed while awaiting its workspace"
                    )
                try:
                    fcntl.flock(
                        descriptor,
                        fcntl.LOCK_EX | fcntl.LOCK_NB,
                    )
                    acquired = True
                except BlockingIOError:
                    time.sleep(0.05)
            yield
        finally:
            if acquired:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def _replay_freeze_identity(
        self,
        *,
        prompt_kind: PromptKind,
    ) -> GeneratedArtifactFreezeIdentity:
        prompt_entry = self.prompt_registry.entry_for(prompt_kind)
        return GeneratedArtifactFreezeIdentity(
            tool_hash=self._execution_tool_hash(containment_backend=detect_capabilities().backend),
            policy_hash=self._source_policy_hash(),
            prompt_hash=prompt_entry.content_hash.removeprefix("sha256:"),
            plugin_hash=hashlib.sha256(b"lattice.generated-cad:no-project-plugin:v1").hexdigest(),
        )

    def _replay_transaction_cache_key(
        self,
        request: GeneratedCadRequest,
        *,
        prompt_kind: PromptKind,
        recipe_selection: BoundSelection | None = None,
        canonical_state: UniversalProjectState | None = None,
    ) -> str:
        """Key one whole authoring+verification+publication transaction.

        Deliberately independent of ``generation``/``execution_id``: this is
        the cross-request replay cache, distinct from the per-generation
        workspace identity computed by ``_workspace_key``.  v1 is coarse by
        design -- the prompt-registry component is the whole-registry
        ``reference`` hash, so editing any single prompt invalidates every
        cached transaction, not just the ones that used it.
        """
        identity = self._replay_freeze_identity(prompt_kind=prompt_kind)
        return hashlib.sha256(
            _canonical(
                {
                    "authoring_model_id": authoring_model_id(),
                    "authoring_provider": resolved_authoring_provider(),
                    "authoring_thinking": resolved_authoring_thinking(),
                    "contract_versions": {
                        "artifact": GENERATED_CAD_ARTIFACT_CONTRACT_VERSION,
                        "request": GENERATED_CAD_CONTRACT_VERSION,
                    },
                    "freeze_identity": {
                        "plugin_hash": identity.plugin_hash,
                        "policy_hash": identity.policy_hash,
                        "prompt_hash": identity.prompt_hash,
                        "tool_hash": identity.tool_hash,
                    },
                    "kind": "generated-cad-transaction-replay/1",
                    "prompt_registry_reference": self.prompt_registry.reference,
                    "request_sha256": request.request_sha256,
                    "requirement_set_sha256": (
                        self._requirement_set_sha256(request, canonical_state)
                        if canonical_state is not None
                        else self._requirement_set_sha256(request)
                    ),
                    "recipe_selection_sha256": (
                        None
                        if recipe_selection is None
                        else recipe_selection.bundle.selection_sha256
                    ),
                }
            )
        ).hexdigest()

    @contextmanager
    def _replay_cache_transaction_lock(
        self,
        cache_key: str,
        *,
        cancelled: Any,
        deadline: float,
    ) -> Iterator[None]:
        if fcntl is None:
            raise GeneratedCadExecutionError("generated-CAD replay cache locking is unavailable")
        if not isinstance(cache_key, str) or not _SHA256.fullmatch(cache_key):
            raise GeneratedCadExecutionError("generated-CAD replay cache key is invalid")
        lock_root = self.root / "replay-cache" / "locks"
        self._reject_symlink_components(lock_root)
        lock_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if lock_root.is_symlink():
            raise GeneratedCadExecutionError("generated-CAD replay cache lock root is invalid")
        flags = os.O_CREAT | os.O_RDWR
        flags |= getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(lock_root / f"{cache_key}.lock", flags, 0o600)
        except OSError as exc:
            raise GeneratedCadExecutionError(
                "generated-CAD replay cache lock is unavailable"
            ) from exc
        acquired = False
        try:
            descriptor_stat = os.fstat(descriptor)
            if not stat.S_ISREG(descriptor_stat.st_mode) or descriptor_stat.st_nlink != 1:
                raise GeneratedCadExecutionError("generated-CAD replay cache lock is invalid")
            while not acquired:
                if cancelled is not None and cancelled.is_set():
                    raise GeneratedCadExecutionError(
                        "generated-CAD execution was canceled while awaiting replay"
                    )
                if time.monotonic() >= deadline:
                    raise GeneratedCadExecutionError(
                        "generated-CAD deadline elapsed while awaiting replay"
                    )
                try:
                    fcntl.flock(
                        descriptor,
                        fcntl.LOCK_EX | fcntl.LOCK_NB,
                    )
                    acquired = True
                except BlockingIOError:
                    time.sleep(0.05)
            yield
        finally:
            if acquired:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def _replay_cache_store(self) -> OwnerPrivateArtifactStore:
        return OwnerPrivateArtifactStore(self.root / "replay-cache" / "store")

    def _replay_cache_index_path(self, cache_key: str) -> Path:
        if not isinstance(cache_key, str) or not _SHA256.fullmatch(cache_key):
            raise GeneratedCadExecutionError("generated-CAD replay cache key is invalid")
        index_root = self.root / "replay-cache" / "index"
        self._reject_symlink_components(index_root)
        index_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if index_root.is_symlink():
            raise GeneratedCadExecutionError("generated-CAD replay cache index root is invalid")
        return index_root / f"{cache_key}.json"

    def _cached_result_has_original_evidence(
        self,
        result: Mapping[str, Any],
        *,
        expected_request_sha256: str,
    ) -> bool:
        """Revalidate retained pass evidence and every published artifact ref."""

        read_artifact = getattr(self.artifact_store, "read_bytes", None)
        if not callable(read_artifact):
            return False
        try:
            if set(result) != {"artifacts", "events", "output"}:
                return False
            output = result["output"]
            artifacts = result["artifacts"]
            if not isinstance(output, Mapping) or not isinstance(artifacts, list):
                return False
            provenance = output["execution_provenance"]
            verification_value = output["verification_report"]
            if (
                output.get("status") != "success"
                or output.get("tool_id") != "cad.generated_part"
                or output.get("artifact_count") != len(artifacts)
                or not isinstance(provenance, Mapping)
                or provenance.get("request_sha256") != expected_request_sha256
                or not isinstance(verification_value, Mapping)
            ):
                return False
            report = truthful_completion_report(dict(verification_value))
            if not report.success:
                return False

            refs: list[ArtifactRef] = []
            contents: dict[str, bytes] = {}
            for value in artifacts:
                if not isinstance(value, dict):
                    return False
                ref = ArtifactRef(
                    id=value.get("id"),
                    kind=value.get("kind"),
                    media_type=value.get("media_type"),
                    sha256=value.get("sha256"),
                    size_bytes=value.get("size_bytes"),
                    generation=value.get("generation"),
                )
                if ref.to_mapping() != value or ref.kind in contents:
                    return False
                contents[ref.kind] = read_artifact(ref)
                refs.append(ref)
            if len(refs) != len(artifacts) or "part_ir" not in contents:
                return False

            manifest = json.loads(contents["part_ir"].decode("utf-8"))
            if not isinstance(manifest, dict):
                return False
            refs_by_kind = {ref.kind: ref for ref in refs}
            step = refs_by_kind.get("step")
            stl = refs_by_kind.get("stl")
            source = refs_by_kind.get("script")
            return (
                step is not None
                and stl is not None
                and source is not None
                and manifest.get("contract_version")
                == GENERATED_CAD_ARTIFACT_CONTRACT_VERSION
                and manifest.get("publication_status")
                == PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS.value
                and manifest.get("verdict") == Verdict.PASS.value
                and manifest.get("request_sha256") == expected_request_sha256
                and manifest.get("source_sha256") == source.sha256
                and manifest.get("step_sha256") == step.sha256
                and manifest.get("stl_sha256") == stl.sha256
                and manifest.get("verification_report") == dict(verification_value)
                and provenance.get("source_sha256") == source.sha256
                and provenance.get("canonical_graph_sha256")
                == manifest.get("canonical_graph_sha256")
                and provenance.get("canonical_state_sha256")
                == manifest.get("canonical_state_sha256")
            )
        except (
            ArtifactError,
            GeneratedCadExecutionError,
            KeyError,
            OSError,
            TypeError,
            UnicodeError,
            ValueError,
            json.JSONDecodeError,
        ):
            return False

    def _replay_cache_lookup(
        self,
        cache_key: str,
        *,
        expected_request_sha256: str,
    ) -> tuple[dict[str, Any], str] | None:
        """Return a cached ``(result, original_call_id)`` pair, or ``None``.

        Every failure mode -- a missing entry, a corrupt receipt, a
        tampered or missing CAS object, or a request-identity mismatch --
        degrades to a cache miss.  A replay cache must never risk serving a
        possibly-wrong result; whenever anything looks off it falls through
        to fresh authoring instead of raising.
        """
        try:
            index_path = self._replay_cache_index_path(cache_key)
            if index_path.is_symlink() or not index_path.is_file():
                return None
            ref, stored_cache_key, original_call_id, stored_request_sha256 = (
                _parse_replay_cache_receipt(index_path.read_bytes())
            )
            if stored_cache_key != cache_key or stored_request_sha256 != expected_request_sha256:
                return None
            result = json.loads(self._replay_cache_store().read_bytes(ref).decode("utf-8"))
            if not isinstance(result, dict):
                return None
            provenance = result.get("output")
            if not isinstance(provenance, Mapping):
                return None
            execution_provenance = provenance.get("execution_provenance")
            if (
                not isinstance(execution_provenance, Mapping)
                or execution_provenance.get("request_sha256") != expected_request_sha256
                or not self._cached_result_has_original_evidence(
                    result,
                    expected_request_sha256=expected_request_sha256,
                )
            ):
                return None
            return result, original_call_id
        except (
            GeneratedCadExecutionError,
            GeneratedArtifactFreezeError,
            OSError,
            UnicodeError,
            json.JSONDecodeError,
        ):
            return None

    def _replay_cache_store_result(
        self,
        cache_key: str,
        result: Mapping[str, Any],
        *,
        request_sha256: str,
        original_call_id: str,
    ) -> None:
        """Best-effort publish of a completed transaction for future replay.

        A failure here must never fail the request that already succeeded:
        it only means the next identical fresh brief re-authors instead of
        replaying.  The index entry is written at most once per key -- the
        first published transaction for a brief wins and later writers
        never overwrite it -- because authoring and verification sample a
        model and are not themselves deterministic, so a later transaction
        for the same inputs could legitimately differ from the first.
        """
        try:
            index_path = self._replay_cache_index_path(cache_key)
            ref = self._replay_cache_store().freeze_bytes(_canonical(dict(result)))
            receipt = _replay_cache_receipt(
                ref,
                cache_key=cache_key,
                request_sha256=request_sha256,
                original_call_id=original_call_id,
            )
            temporary = index_path.with_name(
                f".{index_path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
            )
            descriptor = os.open(
                temporary,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            try:
                view = memoryview(receipt)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        raise OSError("short generated-CAD replay cache write")
                    view = view[written:]
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            try:
                os.link(temporary, index_path)
            except FileExistsError:
                pass
            finally:
                temporary.unlink(missing_ok=True)
        except (
            GeneratedArtifactFreezeError,
            GeneratedCadExecutionError,
            GeneratedCadRequestError,
            OSError,
        ):
            pass

    def _record_failed_source(
        self,
        workspace: GeneratedEngineeringWorkspace,
        *,
        source_files: Mapping[str, bytes],
        source_path: str,
        requirement_ids: tuple[str, ...],
        prompt_kind: PromptKind,
        parent_revision_id: str | None,
        failure: BaseException,
        cancelled: bool,
    ) -> str | None:
        source = source_files.get(source_path)
        if source is None or not source_files:
            return parent_revision_id
        source_policy = ValidationOutcome.PASS
        for retained_source in source_files.values():
            try:
                validate_source(
                    retained_source.decode("utf-8"),
                    policy="untrusted_recipe",
                )
            except (SourcePolicyError, UnicodeDecodeError):
                source_policy = ValidationOutcome.FAIL
                break
        message = f"{type(failure).__name__}: {str(failure)}".replace("\x00", "")[
            :MAX_GENERATED_CAD_FAILURE_CHARS
        ]
        classification = _diagnostic_class_for_failure(message)
        prompt_entry = self.prompt_registry.entry_for(prompt_kind)
        try:
            revision = workspace.record_source_candidate(
                dict(source_files),
                SourceCandidateMetadata(
                    prompt_identity=prompt_kind.value,
                    prompt_version=prompt_entry.semantic_version,
                    model_identity=authoring_model_id(),
                    purpose="retain a failed generated-CAD source candidate for diagnosis",
                    source_policy=source_policy,
                    compile=(
                        ValidationOutcome.CANCELLED if cancelled else ValidationOutcome.BLOCKED
                    ),
                    execution=(
                        ValidationOutcome.CANCELLED if cancelled else ValidationOutcome.FAIL
                    ),
                    tests=ValidationOutcome.NOT_RUN,
                    artifacts=ValidationOutcome.NOT_RUN,
                    evidence=ValidationOutcome.NOT_RUN,
                    diagnostics=(message,),
                    requirements_expected_to_change=requirement_ids,
                    artifact_hashes={},
                    failure_classification=classification.value,
                    cancelled=cancelled,
                    parent_revision_id=parent_revision_id,
                ),
            )
        except WorkspaceError as exc:
            raise GeneratedCadExecutionError(
                f"failed generated source could not be retained: {exc}"
            ) from exc
        return revision.revision_id

    def _record_prepared_source(
        self,
        workspace: GeneratedEngineeringWorkspace,
        *,
        candidate: _PreparedGeneratedCad,
        requirement_ids: tuple[str, ...],
        prompt_kind: PromptKind,
        parent_revision_id: str | None,
    ) -> _PreparedGeneratedCad:
        prompt_entry = self.prompt_registry.entry_for(prompt_kind)
        artifact_hashes = _workspace_artifact_hashes(candidate)
        try:
            step_bytes = _bounded_regular_file_bytes(
                candidate.paths["step"],
                expected_sha256=candidate.hashes["step"],
                expected_size=candidate.sizes["step"],
            )
            stl_bytes = _bounded_regular_file_bytes(
                candidate.paths["stl"],
                expected_sha256=candidate.hashes["stl"],
                expected_size=candidate.sizes["stl"],
            )
            for source_path, source_bytes in sorted(candidate.source_files.items()):
                source_digest = hashlib.sha256(source_bytes).hexdigest()
                source_artifact_id = (
                    _workspace_artifact_id("source", source_digest)
                    if len(candidate.source_files) == 1 and source_path == candidate.source_path
                    else _workspace_module_source_artifact_id(
                        source_path,
                        source_digest,
                    )
                )
                workspace.record_artifact(
                    source_artifact_id,
                    source_bytes,
                    artifact_type="source",
                    media_type="text/x-python",
                    metadata={"logical_path": source_path},
                )
            workspace.record_artifact(
                _workspace_artifact_id("step", candidate.hashes["step"]),
                step_bytes,
                artifact_type="step",
                media_type="model/step",
                metadata={"canonical": True},
            )
            workspace.record_artifact(
                _workspace_artifact_id("stl", candidate.hashes["stl"]),
                stl_bytes,
                artifact_type="stl",
                media_type="model/stl",
                metadata={"canonical": True},
            )
            if candidate.project_runtime is not None:
                frozen_store = OwnerPrivateArtifactStore(
                    self.root / "frozen-artifacts" / workspace.manifest.workspace_id
                )
                for module in candidate.project_runtime.modules:
                    for kind, digest, size, media_type in (
                        (
                            "step",
                            module.build.step_digest,
                            module.build.step_size,
                            "model/step",
                        ),
                        (
                            "stl",
                            module.build.stl_digest,
                            module.build.stl_size,
                            "model/stl",
                        ),
                    ):
                        ref = FrozenArtifactRef(
                            sha256=digest,
                            size_bytes=size,
                            logical_id=f"sha256-{digest}",
                        )
                        workspace.record_artifact(
                            _workspace_module_artifact_id(
                                kind,
                                module.module_id,
                                digest,
                            ),
                            frozen_store.read_bytes(ref),
                            artifact_type=kind,
                            media_type=media_type,
                            metadata={
                                "canonical": True,
                                "logical_path": module.path,
                                "module_id": module.module_id,
                            },
                        )
                runtime_bytes = _canonical(
                    _generated_project_runtime_mapping(candidate.project_runtime)
                )
                runtime_digest = hashlib.sha256(runtime_bytes).hexdigest()
                workspace.record_artifact(
                    _workspace_artifact_id(
                        "project-runtime",
                        runtime_digest,
                    ),
                    runtime_bytes,
                    artifact_type="execution-provenance",
                    media_type="application/json",
                    metadata={
                        "assurance": "module-builds-pass-assembly-unverified",
                        "project_id": candidate.project_runtime.project_id,
                    },
                )
            revision = workspace.record_source_candidate(
                dict(candidate.source_files),
                SourceCandidateMetadata(
                    prompt_identity=prompt_kind.value,
                    prompt_version=prompt_entry.semantic_version,
                    model_identity=authoring_model_id(),
                    purpose=(
                        "persist contained source and validated artifacts before "
                        "independent publication evidence"
                    ),
                    source_policy=ValidationOutcome.PASS,
                    compile=ValidationOutcome.PASS,
                    execution=ValidationOutcome.PASS,
                    tests=ValidationOutcome.PASS,
                    artifacts=ValidationOutcome.PASS,
                    evidence=ValidationOutcome.BLOCKED,
                    diagnostics=("publication evidence is pending",),
                    requirements_expected_to_change=requirement_ids,
                    preserve_requirements=requirement_ids,
                    artifact_hashes=artifact_hashes,
                    failure_classification="evidence_pending",
                    parent_revision_id=parent_revision_id,
                ),
            )
        except (GeneratedArtifactFreezeError, OSError, WorkspaceError) as exc:
            raise GeneratedCadExecutionError(
                f"prepared generated source could not be persisted: {exc}",
                model_usage=candidate.model_usage,
            ) from exc
        return replace(candidate, workspace_revision_id=revision.revision_id)

    def _freeze_prepared_artifacts(
        self,
        workspace: GeneratedEngineeringWorkspace,
        *,
        request: GeneratedCadRequest,
        candidate: _PreparedGeneratedCad,
        prompt_kind: PromptKind,
        plugin_mode: bool,
        cancelled: Any,
        deadline: float,
    ) -> _PreparedGeneratedCad:
        """Run the live artifact DAG before source or artifact workspace mutation."""

        prompt_entry = self.prompt_registry.entry_for(prompt_kind)
        if plugin_mode:
            plugin_hash = self._part_builder_plugin_manifest(
                request,
                source_bytes=candidate.source_bytes,
            ).content_hash.removeprefix("sha256:")
        else:
            plugin_hash = hashlib.sha256(b"lattice.generated-cad:no-project-plugin:v1").hexdigest()
        identity = GeneratedArtifactFreezeIdentity(
            tool_hash=self._execution_tool_hash(containment_backend=candidate.containment_backend),
            policy_hash=self._source_policy_hash(),
            prompt_hash=prompt_entry.content_hash.removeprefix("sha256:"),
            plugin_hash=plugin_hash,
        )
        graph_root = (
            self.root / "execution-graphs" / workspace.manifest.workspace_id / "artifact-freeze"
        )
        self._reject_symlink_components(graph_root)
        graph_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if graph_root.is_symlink():
            raise GeneratedCadExecutionError(
                "generated artifact-freeze graph root is invalid",
                model_usage=candidate.model_usage,
            )
        try:
            store = OwnerPrivateArtifactStore(
                self.root / "frozen-artifacts" / workspace.manifest.workspace_id
            )
            frozen = GeneratedArtifactFreezeGraph(
                graph_root,
                store,
                identity,
            ).freeze(
                request_sha256=request.request_sha256,
                logical_source_path=candidate.source_path,
                source=candidate.source_bytes,
                step_path=candidate.paths["step"],
                step_sha256=candidate.hashes["step"],
                step_size=candidate.sizes["step"],
                stl_path=candidate.paths["stl"],
                stl_sha256=candidate.hashes["stl"],
                stl_size=candidate.sizes["stl"],
                canonical_facts_sha256=hashlib.sha256(
                    _canonical(dict(candidate.measured_facts))
                ).hexdigest(),
                external_cancel=(cancelled.is_set if cancelled is not None else None),
                deadline=deadline,
            )
            source_bytes = store.read_bytes(frozen.source)
            step_path = store.path_for(frozen.step)
            stl_path = store.path_for(frozen.stl)
        except (
            GeneratedArtifactFreezeError,
            ExecutionCancelled,
            OSError,
        ) as exc:
            raise GeneratedCadExecutionError(
                "prepared generated artifacts failed their dependency-aware "
                f"freeze: {type(exc).__name__}: {str(exc)[:1_000]}",
                model_usage=candidate.model_usage,
            ) from exc
        source_files = dict(candidate.source_files)
        if source_files.get(candidate.source_path) != source_bytes:
            raise GeneratedCadExecutionError(
                "frozen generated source differs from its governed source map",
                model_usage=candidate.model_usage,
            )
        measured_facts = dict(candidate.measured_facts)
        measured_facts["artifact_freeze_execution_graph"] = {
            **frozen.provenance(),
            "identity": {
                "plugin_hash": identity.plugin_hash,
                "policy_hash": identity.policy_hash,
                "prompt_hash": identity.prompt_hash,
                "tool_hash": identity.tool_hash,
            },
        }
        return replace(
            candidate,
            source_bytes=source_bytes,
            paths={**candidate.paths, "step": step_path, "stl": stl_path},
            measured_facts=measured_facts,
            frozen_artifacts=frozen,
        )

    def _execute_generated_project(
        self,
        workspace: GeneratedEngineeringWorkspace,
        *,
        request: GeneratedCadRequest,
        candidate: _PreparedGeneratedCad,
        prompt_kind: PromptKind,
        contained_runner: Any,
        cancelled: Any,
        deadline: float,
    ) -> _PreparedGeneratedCad:
        """Execute every authored part module through the governed project DAG."""

        prompt_entry = self.prompt_registry.entry_for(prompt_kind)
        identity = GeneratedExecutionIdentity(
            tool_hash=self._execution_tool_hash(containment_backend=candidate.containment_backend),
            policy_hash=self._source_policy_hash(),
            prompt_hash=prompt_entry.content_hash.removeprefix("sha256:"),
            plugin_hash=hashlib.sha256(
                b"lattice.generated-project:no-runtime-plugin:v1"
            ).hexdigest(),
        )
        graph_root = (
            self.root / "execution-graphs" / workspace.manifest.workspace_id / "generated-project"
        )
        self._reject_symlink_components(graph_root)
        graph_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if graph_root.is_symlink():
            raise GeneratedCadExecutionError(
                "generated project graph root is invalid",
                model_usage=candidate.model_usage,
            )
        store = OwnerPrivateArtifactStore(
            self.root / "frozen-artifacts" / workspace.manifest.workspace_id
        )
        try:
            source_files = {
                path: source.decode("utf-8") for path, source in candidate.source_files.items()
            }
        except UnicodeError as exc:
            raise GeneratedCadExecutionError(
                "generated project source map is not valid UTF-8",
                model_usage=candidate.model_usage,
            ) from exc
        token = CancellationToken()
        if cancelled is not None and cancelled.is_set():
            token.cancel()
        builder = _GeneratedCadProjectModuleBuilder(
            self,
            request=request,
            contained_runner=contained_runner,
            store=store,
            identity=identity,
            prebuilt=candidate,
            cancelled=cancelled,
            deadline=deadline,
        )
        try:
            runtime = GeneratedProjectRuntime(
                graph_root,
                builder,
                max_workers=min(4, len(source_files)),
            ).execute(
                source_files,
                f"project-{request.request_sha256[:24]}",
                identity,
                cancellation=token,
            )
            builder._check_interruption(token)
        except (GeneratedProjectRuntimeError, ExecutionCancelled, OSError) as exc:
            raise GeneratedCadExecutionError(
                f"generated project module DAG failed: {type(exc).__name__}: {str(exc)[:1_000]}",
                model_usage=candidate.model_usage,
            ) from exc
        if runtime.status is not EngineeringNodeStatus.PASS:
            raise GeneratedCadExecutionError(
                f"generated project module DAG did not pass: {runtime.status.value}",
                model_usage=candidate.model_usage,
            )
        if len(runtime.modules) != len(source_files):
            raise GeneratedCadExecutionError(
                "generated project module DAG omitted a governed module",
                model_usage=candidate.model_usage,
            )
        measured_facts = dict(candidate.measured_facts)
        measured_facts["generated_project_runtime"] = _generated_project_runtime_mapping(runtime)
        return replace(
            candidate,
            measured_facts=measured_facts,
            project_runtime=runtime,
        )

    def _route_recipe_selection(
        self,
        request: GeneratedCadRequest,
        *,
        cancelled: Any,
        deadline: float,
        max_tokens: int,
    ) -> tuple[BoundSelection | None, ModelUsage | None]:
        """Run the production-only recipe selector before raw source authoring."""

        router = getattr(self, "router", None)
        if router is None:
            return None, None
        router_type = type(router)
        enabled = (
            router_type.__module__ == "model_router.router"
            and router_type.__qualname__ == "Router"
        ) or getattr(self.router, "governed_recipe_selection_version", None) == 1
        if not enabled:
            return None, None
        task = build_selection_task(request.brief)
        brief_words = tuple(re.findall(r"[a-z0-9]+", request.brief.casefold()))
        padded_brief = " " + " ".join(brief_words) + " "
        covered_family_is_named = any(
            " " + " ".join(re.findall(r"[a-z0-9]+", entry.part_family.casefold())) + " "
            in padded_brief
            for entry in task.catalog
            if entry.selectable
        )
        if not covered_family_is_named:
            # The dynamically discovered catalog itself proves that no named
            # selectable family can cover this brief. Raw authoring is then a
            # deterministic host route; do not spend a fallible model call to
            # repeat that catalog fact.
            return None, None
        prompt = _canonical(
            {
                "output_schema": selection_output_schema(),
                "selection_task": task.model_dump(mode="json"),
            }
        ).decode("utf-8")
        text, input_tokens, output_tokens = self.router.call_with_usage_bounded(
            "cad_authoring",
            prompt,
            attempt=0,
            max_tokens=min(max_tokens, HIGH_THINKING_OUTPUT_TOKENS),
            cancel=cancelled,
            deadline=deadline,
        )
        if (
            not isinstance(text, str)
            or isinstance(input_tokens, bool)
            or not isinstance(input_tokens, int)
            or input_tokens < 0
            or isinstance(output_tokens, bool)
            or not isinstance(output_tokens, int)
            or output_tokens < 0
        ):
            raise GeneratedCadExecutionError(
                "generated-CAD recipe selection returned invalid model usage"
            )
        decision = route_brief_selection(request.brief, text)
        model_id = authoring_model_id()
        provider, input_rate, output_rate = authoring_usage_rates(model_id)
        usage = ModelUsage(
            provider=provider,
            model_id=model_id,
            purpose="generated_cad_recipe_selection",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            input_usd_per_mtok=input_rate,
            output_usd_per_mtok=output_rate,
        )
        if decision.disposition == "not_attempted":
            if unrestricted_routing():
                # THE PART GETS BUILT. The router could not place it; raw authoring can,
                # and every downstream check still applies to what it produces.
                _TYPED_PROOF_LOGGER.info(
                    "unrestricted routing: authoring from scratch after %s",
                    _selection_failure_message(decision),
                )
                return None, usage
            raise GeneratedCadExecutionError(
                "generated-CAD recipe selection is not_attempted: "
                + _selection_failure_message(decision),
                model_usage=(usage,),
                repairable=False,
            )
        if decision.disposition == "raw_authoring":
            return None, usage
        if decision.selection is None:
            raise GeneratedCadExecutionError(
                "generated-CAD selected recipe omitted its immutable binding",
                model_usage=(usage,),
                repairable=False,
            )
        return decision.selection, usage

    @staticmethod
    def _selected_recipe_source(selection: BoundSelection) -> str:
        record = next(
            (
                item
                for item in discovered_recipe_records()
                if item.recipe_id == selection.bundle.recipe_id
            ),
            None,
        )
        if record is None or record.source.sha256 != selection.bundle.recipe_source_sha256:
            raise GeneratedCadExecutionError(
                "generated-CAD selected recipe source is unavailable or changed",
                repairable=False,
            )
        return record.source.text

    @staticmethod
    def _declared_output_structure_for(
        selection: BoundSelection | None,
    ) -> dict[str, int]:
        """Derive the expected solid count from immutable pre-execution inputs."""

        if selection is None:
            return {"expected_solid_count": 1}
        bundle_record = getattr(selection.bundle, "record", None)
        static_structure = (
            bundle_record.get("declared_output_structure")
            if isinstance(bundle_record, Mapping)
            else getattr(bundle_record, "declared_output_structure", None)
        )
        parameter_derived = (
            selection.bundle.recipe_id
            == "rcp-lattice-deep-groove-ball-bearing-v1"
        )
        if static_structure is not None and parameter_derived:
            raise GeneratedCadExecutionError(
                "selected recipe has conflicting static and parameter-derived "
                "output structure declarations",
                repairable=False,
            )
        if static_structure is not None:
            try:
                structure = dict(static_structure)
            except (TypeError, ValueError) as exc:
                raise GeneratedCadExecutionError(
                    "selected recipe output structure declaration is not_verifiable",
                    repairable=False,
                ) from exc
            expected_solid_count = structure.get("expected_solid_count")
            if (
                set(structure) != {"expected_solid_count"}
                or isinstance(expected_solid_count, bool)
                or not isinstance(expected_solid_count, int)
                or not 1 <= expected_solid_count <= MAX_GENERATED_CAD_BODIES
            ):
                raise GeneratedCadExecutionError(
                    "selected recipe output structure declaration is not_verifiable",
                    repairable=False,
                )
            return {"expected_solid_count": expected_solid_count}
        if parameter_derived:
            ball_count = selection.bundle.runner_parameters().get("ball_count")
            if (
                isinstance(ball_count, bool)
                or not isinstance(ball_count, int)
                or not 6 <= ball_count <= 32
            ):
                raise GeneratedCadExecutionError(
                    "selected ball-bearing recipe omitted a valid declared ball count",
                    repairable=False,
                )
            return {"expected_solid_count": ball_count + 2}
        return {"expected_solid_count": 1}

    def execute_parts(
        self,
        jobs: Sequence[GeneratedCadPartJob],
        *,
        max_workers: int = GENERATED_CAD_MAX_PARALLEL_PARTS,
        cancelled: Any = None,
        deadline: float | None = None,
        max_tokens: int = GENERATED_CAD_DEFAULT_COMPLETION_TOKENS,
    ) -> tuple[dict[str, Any], ...]:
        """Execute independent part pipelines concurrently, returning input order.

        Jobs are fully validated and snapshotted before any worker starts. Each
        worker then enters the existing content-addressed workspace and replay
        cache paths, so this covers both model-authored and recipe-produced
        parts without creating a second, weaker execution route.
        """

        if isinstance(jobs, (str, bytes)) or not isinstance(jobs, Sequence):
            raise GeneratedCadRequestError("generated-CAD part jobs must be a sequence")
        if not 1 <= len(jobs) <= MAX_GENERATED_CAD_BODIES:
            raise GeneratedCadRequestError(
                f"generated-CAD part jobs must contain 1 to {MAX_GENERATED_CAD_BODIES} entries"
            )
        if (
            isinstance(max_workers, bool)
            or not isinstance(max_workers, int)
            or not 1 <= max_workers <= GENERATED_CAD_MAX_PARALLEL_PARTS
        ):
            raise GeneratedCadRequestError(
                "generated-CAD parallelism must be between 1 and "
                f"{GENERATED_CAD_MAX_PARALLEL_PARTS}"
            )
        if deadline is not None and (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(float(deadline))
            or float(deadline) <= time.monotonic()
        ):
            raise GeneratedCadRequestError("generated-CAD part batch deadline is invalid")
        if cancelled is not None and cancelled.is_set():
            raise GeneratedCadExecutionError("generated-CAD part batch was canceled")

        snapshots: list[tuple[GeneratedCadPartJob, dict[str, Any]]] = []
        part_ids: set[str] = set()
        workspace_keys: set[str] = set()
        for job in jobs:
            if type(job) is not GeneratedCadPartJob:
                raise GeneratedCadRequestError(
                    "generated-CAD part jobs must be exact GeneratedCadPartJob values"
                )
            if job.part_id in part_ids:
                raise GeneratedCadRequestError(
                    f"generated-CAD part id is duplicated: {job.part_id!r}"
                )
            request = GeneratedCadRequest.from_payload(job.payload)
            workspace_key = self._workspace_key(request, generation=job.generation)
            if workspace_key in workspace_keys:
                raise GeneratedCadRequestError(
                    "generated-CAD part jobs must use distinct per-part workspaces"
                )
            part_ids.add(job.part_id)
            workspace_keys.add(workspace_key)
            snapshots.append((job, request.to_payload()))

        worker_count = min(max_workers, len(snapshots))
        with ThreadPoolExecutor(
            max_workers=worker_count,
            thread_name_prefix="generated-cad-part",
        ) as pool:
            futures = [
                pool.submit(
                    self.execute,
                    payload,
                    generation=job.generation,
                    execution_id=job.execution_id,
                    prior_failure=job.prior_failure,
                    cancelled=cancelled,
                    deadline=deadline,
                    max_tokens=max_tokens,
                )
                for job, payload in snapshots
            ]
            ordered: list[dict[str, Any] | None] = [None] * len(futures)
            failures: list[tuple[str, BaseException]] = []
            # Reading futures in input order makes the aggregate deterministic;
            # it does not serialize the already-running workers.
            for index, future in enumerate(futures):
                try:
                    ordered[index] = future.result()
                except Exception as exc:
                    failures.append((snapshots[index][0].part_id, exc))

        if failures:
            generated_failures = [
                failure
                for _part_id, failure in failures
                if isinstance(failure, GeneratedCadExecutionError)
            ]
            details = "; ".join(
                f"{part_id}: {type(failure).__name__}: {str(failure)[:500]}"
                for part_id, failure in failures
            )
            first = generated_failures[0] if generated_failures else None
            raise GeneratedCadExecutionError(
                "generated-CAD parallel part batch failed closed: "
                + details[:MAX_GENERATED_CAD_FAILURE_CHARS],
                model_usage=tuple(
                    usage for failure in generated_failures for usage in failure.model_usage
                ),
                model_usage_tainted=any(
                    failure.model_usage_tainted for failure in generated_failures
                ),
                verification_report=(None if first is None else first.verification_report),
                capability_limit=(None if first is None else first.capability_limit),
                repairable=all(failure.repairable for failure in generated_failures),
            ) from failures[0][1]
        if any(result is None for result in ordered):
            raise AssertionError("parallel generated-CAD part result collection is incomplete")
        return tuple(result for result in ordered if result is not None)

    def execute(
        self,
        payload: Mapping[str, Any],
        *,
        generation: str,
        execution_id: str,
        prior_failure: str = "",
        cancelled: Any = None,
        deadline: float | None = None,
        max_tokens: int = GENERATED_CAD_DEFAULT_COMPLETION_TOKENS,
        max_repair_attempts: int | None = None,
    ) -> dict[str, Any]:
        request = GeneratedCadRequest.from_payload(payload)
        if (
            not isinstance(generation, str)
            or not generation
            or len(generation) > 256
            or not isinstance(execution_id, str)
            or not execution_id
            or len(execution_id) > 256
            or not isinstance(prior_failure, str)
            or "\x00" in prior_failure
            or len(prior_failure) > MAX_GENERATED_CAD_FAILURE_CHARS
        ):
            return self._execute_locked(
                payload,
                generation=generation,
                execution_id=execution_id,
                prior_failure=prior_failure,
                cancelled=cancelled,
                deadline=deadline,
                max_tokens=max_tokens,
                max_repair_attempts=max_repair_attempts,
            )
        if deadline is None:
            effective_deadline = time.monotonic() + GENERATED_CAD_TIMEOUT_SECONDS
        elif (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(float(deadline))
        ):
            return self._execute_locked(
                payload,
                generation=generation,
                execution_id=execution_id,
                prior_failure=prior_failure,
                cancelled=cancelled,
                deadline=deadline,
                max_tokens=max_tokens,
                max_repair_attempts=max_repair_attempts,
            )
        else:
            effective_deadline = float(deadline)
        with self._workspace_execution_lock(
            request,
            generation=generation,
            cancelled=cancelled,
            deadline=effective_deadline,
        ):
            return self._execute_locked(
                payload,
                generation=generation,
                execution_id=execution_id,
                prior_failure=prior_failure,
                cancelled=cancelled,
                deadline=effective_deadline,
                max_tokens=max_tokens,
                max_repair_attempts=max_repair_attempts,
            )

    def _execute_locked(
        self,
        payload: Mapping[str, Any],
        *,
        generation: str,
        execution_id: str,
        prior_failure: str = "",
        cancelled: Any = None,
        deadline: float | None = None,
        max_tokens: int = GENERATED_CAD_DEFAULT_COMPLETION_TOKENS,
        max_repair_attempts: int | None = None,
    ) -> dict[str, Any]:
        request = GeneratedCadRequest.from_payload(payload)
        if not isinstance(generation, str) or not generation or len(generation) > 256:
            raise GeneratedCadExecutionError("generated-CAD generation id is invalid")
        if not isinstance(execution_id, str) or not execution_id or len(execution_id) > 256:
            raise GeneratedCadExecutionError("generated-CAD execution id is invalid")
        if (
            not isinstance(prior_failure, str)
            or "\x00" in prior_failure
            or len(prior_failure) > MAX_GENERATED_CAD_FAILURE_CHARS
        ):
            raise GeneratedCadExecutionError("generated-CAD repair feedback is invalid")
        if max_repair_attempts is None:
            deterministic_repair_max_attempts = self.deterministic_repair_max_attempts
        elif (
            isinstance(max_repair_attempts, bool)
            or not isinstance(max_repair_attempts, int)
            or not 0
            <= max_repair_attempts
            <= MAX_GENERATED_CAD_DETERMINISTIC_REPAIR_ATTEMPTS
        ):
            raise GeneratedCadExecutionError(
                "generated-CAD repair attempts must be between 0 and "
                f"{MAX_GENERATED_CAD_DETERMINISTIC_REPAIR_ATTEMPTS}"
            )
        else:
            deterministic_repair_max_attempts = max_repair_attempts
        if cancelled is not None and cancelled.is_set():
            raise GeneratedCadExecutionError("generated-CAD execution was canceled")
        if deadline is None:
            deadline = time.monotonic() + GENERATED_CAD_TIMEOUT_SECONDS
        if (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(float(deadline))
        ):
            raise GeneratedCadExecutionError("generated-CAD deadline is invalid")
        deadline = float(deadline)
        if deadline <= time.monotonic():
            raise GeneratedCadExecutionError("generated-CAD deadline elapsed")
        selected_recipe, selection_usage = self._route_recipe_selection(
            request,
            cancelled=cancelled,
            deadline=deadline,
            max_tokens=max_tokens,
        )
        declared_output_structure = self._declared_output_structure_for(selected_recipe)
        try:
            workspace = self._workspace_for(request, generation=generation)
            canonical_state = self._validated_canonical_state(
                request,
                workspace.manifest.design_state,
            )
        except VerificationContractError as exc:
            raise GeneratedCadExecutionError(
                f"generated-CAD verification contract derivation failed: {str(exc)[:1_500]}"
            ) from exc
        requirement_ids = self._canonical_requirement_ids(canonical_state)
        existing_revisions = workspace.source_revisions
        accepted_head = workspace.accepted_source_revision
        resumable_revision = next(
            (
                revision
                for revision in reversed(existing_revisions)
                if revision.revision_id == accepted_head
                or revision.base_accepted_revision == accepted_head
            ),
            None,
        )
        parent_revision_id = None if resumable_revision is None else resumable_revision.revision_id
        repair_state = self._repair_state_for(
            workspace,
            request=request,
            execution_id=execution_id,
            requirement_ids=requirement_ids,
        )
        # Only the records that claim to block. The planner also emits records it
        # has explicitly marked non-blocking -- a quantity it could not name a role
        # for, a question it wants preserved but that does not stop authoring --
        # and those stay in the design state, visible and auditable, without
        # refusing the part. `blocking` defaults to True, so a record that does not
        # set it still refuses exactly as it always did.
        planning_issues = tuple(
            record
            for record in (
                *canonical_state.spec.conflicts,
                *canonical_state.spec.unresolved_questions,
            )
            if getattr(record, "blocking", True)
        )
        if planning_issues:
            diagnostics = tuple(record.id for record in planning_issues)
            capability_limit = _capability_limit_mapping(
                repair_state.capability_limit(
                    failed_requirement_ids=set(),
                    unverified_requirement_ids=(
                        set(requirement_ids) - set(repair_state.passing_requirement_ids)
                    ),
                    blocking_diagnostic_ids=diagnostics,
                    safe_partial_artifacts=False,
                )
            )
            self._write_repair_checkpoint(
                workspace,
                repair_state=repair_state,
                requirement_ids=requirement_ids,
                request=request,
                execution_id=execution_id,
                phase="planning-capability-limit",
                source_revision_id=workspace.accepted_source_revision,
                blocked_nodes=("author-generated-source",),
                diagnostics=diagnostics,
                result=capability_limit,
            )
            summaries = "; ".join(record.summary for record in planning_issues)
            raise GeneratedCadExecutionError(
                "generated-CAD planning reached a truthful capability limit: "
                + summaries[:MAX_GENERATED_CAD_FAILURE_CHARS],
                capability_limit=capability_limit,
            )
        absent = publication_adapters_missing(self)
        if absent:
            raise GeneratedCadExecutionError(
                "generated-CAD publication requires independent "
                + ", ".join(absent)
                + "; nothing is authored without them"
            )
        source_files: dict[str, bytes] = (
            dict(workspace.source_files(parent_revision_id))
            if parent_revision_id is not None
            else {}
        )
        requirement_scope = _GeneratedRequirementScope.from_brief(request.brief)
        assembly_mode = requirement_scope.assembly_required
        source_paths = set(source_files)
        if assembly_mode:
            if source_files:
                try:
                    _validate_generated_project_source_files(source_files)
                except AuthoringProtocolError as exc:
                    raise GeneratedCadExecutionError(
                        f"generated-CAD project workspace contains invalid source modules: {exc}"
                    ) from exc
        elif (
            source_paths
            - {
                GENERATED_ENGINEERING_SOURCE_PATH,
                _GENERATED_PART_BUILDER_SOURCE_PATH,
            }
            or len(source_paths) > 1
        ):
            raise GeneratedCadExecutionError(
                "generated-CAD compatibility workspace contains unsupported source modules"
            )
        host_diagnostic = (
            _diagnostic_class_for_failure(prior_failure) if prior_failure.strip() else None
        )
        persisted_plugin = _GENERATED_PART_BUILDER_SOURCE_PATH in source_files
        plugin_mode = not assembly_mode and (
            host_diagnostic is DiagnosticClass.CAPABILITY_LIMIT_REACHED or persisted_plugin
        )
        source_path = (
            _GENERATED_PART_BUILDER_SOURCE_PATH
            if plugin_mode
            else GENERATED_ENGINEERING_SOURCE_PATH
        )
        restored_plugin_binding = (
            self._restore_part_builder_plugin_binding(
                workspace,
                execution_id=execution_id,
            )
            if persisted_plugin
            else None
        )
        if plugin_mode and not persisted_plugin:
            # The host-classified gap replaces the compatibility entry point;
            # the model receives no authority to edit both source domains.
            source_files = {}
        initial_prompt_kind = (
            PromptKind.COMPILER_SOURCE_POLICY
            if plugin_mode and host_diagnostic is DiagnosticClass.CAPABILITY_LIMIT_REACHED
            else _prompt_kind_for_failure(prior_failure)
        )
        if initial_prompt_kind is None:
            diagnostics = (DiagnosticClass.CAPABILITY_LIMIT_REACHED.value,)
            capability_limit = _capability_limit_mapping(
                repair_state.capability_limit(
                    failed_requirement_ids=set(),
                    unverified_requirement_ids=(
                        set(requirement_ids) - set(repair_state.passing_requirement_ids)
                    ),
                    blocking_diagnostic_ids=diagnostics,
                    safe_partial_artifacts=parent_revision_id is not None,
                )
            )
            self._write_repair_checkpoint(
                workspace,
                repair_state=repair_state,
                requirement_ids=requirement_ids,
                request=request,
                execution_id=execution_id,
                phase="repair-capability-limit",
                source_revision_id=parent_revision_id,
                blocked_nodes=("author-generated-source",),
                diagnostics=diagnostics,
                result=capability_limit,
            )
            raise GeneratedCadExecutionError(
                "generated-CAD repair reached a truthful capability limit",
                capability_limit=capability_limit,
            )

        def contained_runner(
            script: str | Path,
            params: dict[str, Any],
            out_dir: str | Path,
            name: str = "part",
            hole_probes: list[dict[str, Any]] | None = None,
            timeout_s: int | None = None,
            *,
            wall_probes: list[dict[str, Any]] | None = None,
            trust_mode: str = "generated_cad",
        ):
            if trust_mode != "generated_cad":
                raise RuntimeError("generated-CAD runner trust mode cannot be downgraded")
            # Resolved per call so a run is configured by its environment, not by whenever
            # this closure happened to be defined.
            if timeout_s is None:
                timeout_s = contained_wall_seconds()
            raw_source_path = Path(script)
            if raw_source_path.is_symlink():
                raise RuntimeError("generated-CAD source path is invalid")
            source_path = raw_source_path.resolve(strict=True)
            if not source_path.is_file():
                raise RuntimeError("generated-CAD source path is invalid")
            source = source_path.read_text(encoding="utf-8")
            return run_generated_part_source(
                source,
                params,
                out_dir,
                name=name,
                hole_probes=hole_probes,
                wall_probes=wall_probes,
                timeout_s=timeout_s,
                cancel_probe=(cancelled.is_set if cancelled is not None else None),
                deadline=deadline,
            )

        if selected_recipe is not None and (assembly_mode or plugin_mode):
            raise GeneratedCadExecutionError(
                "generated-CAD recipe selection cannot target assembly or plugin authoring",
                model_usage=(() if selection_usage is None else (selection_usage,)),
                repairable=False,
            )
        selected_recipe_source = (
            None
            if selected_recipe is None
            else self._selected_recipe_source(selected_recipe)
        )
        recipe_candidate_pending = selected_recipe is not None
        selection_usage_pending = selection_usage is not None
        authoring_models: list[_CapturedAuthoringModel] = []
        active_plugin_binding = restored_plugin_binding
        model_reservation_ids: list[str] = []
        deterministic_repair_history: list[dict[str, object]] = []
        deterministic_repair_usage: list[ModelUsage] = []
        deterministic_repair_scores: list[tuple[int, float]] = []

        def reserve_model_call(
            prompt_kind: PromptKind,
            _bounded_max_tokens: int,
        ) -> str:
            repair_prompt = RepairPromptKind(prompt_kind.value)
            ordinal = len(repair_state.attempt_reservations)
            reservation_id = (
                "reservation-"
                + hashlib.sha256(
                    _canonical(
                        {
                            "execution_id": execution_id,
                            "ordinal": ordinal,
                            "prompt_kind": repair_prompt.value,
                            "request_sha256": request.request_sha256,
                        }
                    )
                ).hexdigest()[:24]
            )
            reservation = repair_state.reserve_attempt(
                reservation_id,
                repair_prompt,
                token_limit=GENERATED_CAD_REPAIR_TOKEN_RESERVATION,
            )
            if reservation is None:
                diagnostics = ("DIAG-generated-cad-repair-budget-exhausted",)
                capability_limit = _capability_limit_mapping(
                    repair_state.capability_limit(
                        failed_requirement_ids=set(),
                        unverified_requirement_ids=(
                            set(requirement_ids) - set(repair_state.passing_requirement_ids)
                        ),
                        blocking_diagnostic_ids=diagnostics,
                        safe_partial_artifacts=parent_revision_id is not None,
                    )
                )
                self._write_repair_checkpoint(
                    workspace,
                    repair_state=repair_state,
                    requirement_ids=requirement_ids,
                    request=request,
                    execution_id=execution_id,
                    phase="repair-budget-capability-limit",
                    source_revision_id=parent_revision_id,
                    blocked_nodes=("author-generated-source",),
                    diagnostics=diagnostics,
                    result=capability_limit,
                )
                raise GeneratedCadExecutionError(
                    "generated-CAD authoring exhausted its persisted repair budget",
                    capability_limit=capability_limit,
                )
            self._write_repair_checkpoint(
                workspace,
                repair_state=repair_state,
                requirement_ids=requirement_ids,
                request=request,
                execution_id=execution_id,
                phase="provider-call-reserved",
                source_revision_id=parent_revision_id,
                pending_nodes=("author-generated-source",),
            )
            model_reservation_ids.append(reservation.reservation_id)
            return reservation.reservation_id

        def reconcile_model_call(
            reservation_id: str,
            tokens_used: int | None,
        ) -> None:
            reservation = repair_state.reconcile_attempt(
                reservation_id,
                tokens_used=tokens_used,
            )
            self._write_repair_checkpoint(
                workspace,
                repair_state=repair_state,
                requirement_ids=requirement_ids,
                request=request,
                execution_id=execution_id,
                phase=(
                    "provider-call-settled"
                    if not reservation.usage_tainted
                    else "provider-call-usage-indeterminate"
                ),
                source_revision_id=parent_revision_id,
                completed_nodes=("author-generated-source",),
                diagnostics=(
                    () if not reservation.usage_tainted else ("indeterminate-provider-usage",)
                ),
            )

        def author_candidate(
            repair_feedback: str,
            prompt_kind: PromptKind = PromptKind.INITIAL_IMPLEMENTATION,
        ) -> _PreparedGeneratedCad:
            nonlocal active_plugin_binding, parent_revision_id
            nonlocal recipe_candidate_pending, selection_usage_pending
            if cancelled is not None and cancelled.is_set():
                raise GeneratedCadExecutionError("generated-CAD execution was canceled")
            if time.monotonic() >= deadline:
                raise GeneratedCadExecutionError("generated-CAD deadline elapsed")
            using_recipe = recipe_candidate_pending
            if using_recipe:
                if (
                    selected_recipe is None
                    or selected_recipe_source is None
                    or selection_usage is None
                ):
                    raise AssertionError("selected recipe execution state is incomplete")
                verify_bound_selection(selected_recipe, request.brief)
                model: _CapturedAuthoringModel | _SelectedRecipeModel = _SelectedRecipeModel(
                    selected_recipe_source,
                    source_path=source_path,
                    usage=selection_usage,
                )
            else:
                authored_model = _CapturedAuthoringModel(
                    self.router,
                    cancelled=cancelled,
                    deadline=deadline,
                    max_tokens=max_tokens,
                    prompt_registry=self.prompt_registry,
                    prompt_kind=prompt_kind,
                    source_files=source_files,
                    requirement_ids=requirement_ids,
                    overall_size_mm=(None if assembly_mode else request.overall_size_mm),
                    tolerance_mm=(None if assembly_mode else request.tolerance_mm),
                    source_path=source_path,
                    target_intent=(PatchIntent.PLUGIN if plugin_mode else None),
                    project_mode=assembly_mode,
                    reserve_model_call=reserve_model_call,
                    reconcile_model_call=reconcile_model_call,
                    design_context=_host_design_context(self.material_provenance),
                )
                authoring_models.append(authored_model)
                model = authored_model
            loop = self.generation_loop_factory(
                model=model,
                runner=contained_runner,
                trust_mode="generated_cad",
                admit_survivors=False,
            )
            actionable_feedback = _actionable_dimensional_repair_feedback(
                repair_feedback,
                overall_size_mm=(None if assembly_mode else request.overall_size_mm),
                tolerance_mm=(None if assembly_mode else request.tolerance_mm),
            )
            delegated_repair = False
            try:
                part_brief = (
                    request.to_project_entry_brief(output_root=self.root / "runs")
                    if assembly_mode
                    else request.to_part_brief(
                        output_root=self.root / "runs",
                        internal_features=_briefed_internal_features(
                            self.material_provenance
                        ),
                    )
                )
                if using_recipe:
                    assert selected_recipe is not None
                    part_brief = replace(
                        part_brief,
                        parameters=selected_recipe.bundle.runner_parameters(),
                    )
                result = loop.generate_part(
                    part_brief,
                    prior_failure=actionable_feedback,
                )
                expected_source = model.source_files.get(source_path)
                if result.source is None:
                    # GenerationLoop retains model-call failures in its result
                    # instead of raising them.  Do not turn that provider or
                    # protocol failure into a source-integrity diagnosis: the
                    # governed bundle has no executed-source counterpart yet.
                    failure_detail = "; ".join(result.failure_reasons)
                    raise GeneratedCadExecutionError(
                        "generated-CAD authoring produced no executed source: "
                        + (failure_detail[:1_500] or "generation loop returned no source"),
                        model_usage=model.usage,
                        model_usage_tainted=model.usage_tainted,
                    )
                if expected_source is None:
                    raise GeneratedCadExecutionError(
                        "generated-CAD authoring produced executed source without "
                        "a governed PatchBundle",
                        model_usage=model.usage,
                        model_usage_tainted=model.usage_tainted,
                    )
                executed_source = result.source.encode("utf-8")
                if executed_source != expected_source:
                    first_difference = next(
                        (
                            index
                            for index, (governed, executed) in enumerate(
                                zip(expected_source, executed_source)
                            )
                            if governed != executed
                        ),
                        min(len(expected_source), len(executed_source)),
                    )
                    governed_byte = (
                        expected_source[first_difference]
                        if first_difference < len(expected_source)
                        else None
                    )
                    executed_byte = (
                        executed_source[first_difference]
                        if first_difference < len(executed_source)
                        else None
                    )
                    raise GeneratedCadExecutionError(
                        "executed source differs from the governed PatchBundle "
                        "("
                        f"governed_sha256={hashlib.sha256(expected_source).hexdigest()}, "
                        f"executed_sha256={hashlib.sha256(executed_source).hexdigest()}, "
                        f"governed_bytes={len(expected_source)}, "
                        f"executed_bytes={len(executed_source)}, "
                        f"first_difference={first_difference}, "
                        f"governed_byte={governed_byte}, "
                        f"executed_byte={executed_byte}"
                        ")",
                        model_usage=model.usage,
                        model_usage_tainted=model.usage_tainted,
                    )
                if result.verdict is Verdict.REPAIRABLE:
                    feedback_record, score = _deterministic_repair_feedback_record(
                        result,
                        part_brief,
                        repair_attempt=len(deterministic_repair_history) + 1,
                        source_path=source_path,
                        preserve_requirement_ids=tuple(
                            sorted(repair_state.passing_requirement_ids)
                        ),
                        previous_score=(
                            deterministic_repair_scores[-1]
                            if deterministic_repair_scores
                            else None
                        ),
                    )
                    deterministic_repair_history.append(feedback_record)
                    deterministic_repair_scores.append(score)
                    deterministic_repair_usage.extend(model.usage)
                    retained_files = dict(model.source_files)
                    repair_failure = GeneratedCadExecutionError(
                        "generated deterministic candidate requires reauthoring: "
                        + "; ".join(result.failure_reasons)[:1_500],
                        model_usage=tuple(deterministic_repair_usage),
                        model_usage_tainted=model.usage_tainted,
                    )
                    actual_kind = (
                        model.applied_prompt_kind if model.bundles else prompt_kind
                    )
                    parent_revision_id = self._record_failed_source(
                        workspace,
                        source_files=retained_files,
                        source_path=source_path,
                        requirement_ids=requirement_ids,
                        prompt_kind=actual_kind,
                        parent_revision_id=parent_revision_id,
                        failure=repair_failure,
                        cancelled=False,
                    )
                    self._write_repair_checkpoint(
                        workspace,
                        repair_state=repair_state,
                        requirement_ids=requirement_ids,
                        request=request,
                        execution_id=execution_id,
                        phase="deterministic-repair-required",
                        source_revision_id=parent_revision_id,
                        completed_nodes=("execute-contained-cad",),
                        pending_nodes=("author-generated-source",),
                        diagnostics=(DiagnosticClass.DIMENSIONAL_FAILURE.value,),
                        result=feedback_record,
                    )
                    source_files.clear()
                    source_files.update(retained_files)
                    if using_recipe:
                        recipe_candidate_pending = False
                    if (
                        len(deterministic_repair_history)
                        > deterministic_repair_max_attempts
                    ):
                        # A score tells the machine whether repair improved. It does not
                        # tell a person what failed. The exact deterministic reason is
                        # already retained in `feedback_record`; carry the same fact into
                        # the terminal refusal instead of making a reader find another
                        # artifact and infer what `(1, 0.125641262882)` meant.
                        latest_failure = "; ".join(result.failure_reasons)[:1_000]
                        raise GeneratedCadExecutionError(
                            "generated part did not pass deterministic generation checks: "
                            "generated-CAD deterministic repair attempts exhausted "
                            f"after {len(deterministic_repair_history)} repairable "
                            f"candidates; latest score={score}; latest failure: "
                            f"{latest_failure or 'no deterministic failure detail was recorded'}",
                            model_usage=tuple(deterministic_repair_usage),
                            model_usage_tainted=model.usage_tainted,
                            repairable=False,
                        )
                    delegated_repair = True
                    return author_candidate(
                        _deterministic_repair_prompt(feedback_record),
                        _deterministic_repair_prompt_kind(result),
                    )
                candidate_usage = (*deterministic_repair_usage, *model.usage)
                prepared = self._prepare_candidate(
                    request,
                    result,
                    source_path=source_path,
                    model_usage=candidate_usage,
                    cancelled=cancelled,
                    deadline=deadline,
                    rebuild_parameters=(
                        selected_recipe.bundle.runner_parameters()
                        if using_recipe and selected_recipe is not None
                        else ({} if assembly_mode else None)
                    ),
                    declared_output_structure=declared_output_structure,
                )
                prepared = replace(
                    prepared,
                    source_files=dict(model.source_files),
                )
                prepared = self._freeze_prepared_artifacts(
                    workspace,
                    request=request,
                    candidate=prepared,
                    prompt_kind=model.applied_prompt_kind,
                    plugin_mode=plugin_mode,
                    cancelled=cancelled,
                    deadline=deadline,
                )
                if assembly_mode:
                    prepared = self._execute_generated_project(
                        workspace,
                        request=request,
                        candidate=prepared,
                        prompt_kind=model.applied_prompt_kind,
                        contained_runner=contained_runner,
                        cancelled=cancelled,
                        deadline=deadline,
                    )
            except Exception as exc:
                if delegated_repair:
                    raise
                retained_files = dict(model.source_files)
                actual_kind = model.applied_prompt_kind if model.bundles else prompt_kind
                parent_revision_id = self._record_failed_source(
                    workspace,
                    source_files=retained_files,
                    source_path=source_path,
                    requirement_ids=requirement_ids,
                    prompt_kind=actual_kind,
                    parent_revision_id=parent_revision_id,
                    failure=exc,
                    cancelled=cancelled is not None and cancelled.is_set(),
                )
                self._write_repair_checkpoint(
                    workspace,
                    repair_state=repair_state,
                    requirement_ids=requirement_ids,
                    request=request,
                    execution_id=execution_id,
                    phase="candidate-failed",
                    source_revision_id=parent_revision_id,
                    blocked_nodes=("verify-generated-source",),
                    diagnostics=(
                        _diagnostic_class_for_failure(f"{type(exc).__name__}: {str(exc)}").value,
                    ),
                    cancelled=cancelled is not None and cancelled.is_set(),
                )
                source_files.clear()
                source_files.update(retained_files)
                raise
            if using_recipe:
                recipe_candidate_pending = False
            selection_usage_pending = False
            prepared = self._record_prepared_source(
                workspace,
                candidate=prepared,
                requirement_ids=requirement_ids,
                prompt_kind=model.applied_prompt_kind,
                parent_revision_id=parent_revision_id,
            )
            if plugin_mode:
                prepared = self._accept_part_builder_plugin(
                    workspace,
                    request=request,
                    execution_id=execution_id,
                    candidate=prepared,
                    previous_binding=active_plugin_binding,
                    cancelled=cancelled,
                    deadline=deadline,
                )
                active_plugin_binding = prepared.plugin_binding
            parent_revision_id = prepared.workspace_revision_id
            self._write_repair_checkpoint(
                workspace,
                repair_state=repair_state,
                requirement_ids=requirement_ids,
                request=request,
                execution_id=execution_id,
                phase="candidate-prepared",
                source_revision_id=parent_revision_id,
                completed_nodes=(
                    "author-generated-source",
                    "execute-contained-cad",
                    "freeze-generated-artifacts",
                    *(("execute-generated-project",) if assembly_mode else ()),
                ),
                pending_nodes=("verify-generated-source",),
                artifact_hashes=_workspace_artifact_hashes(prepared),
                plugin_binding=prepared.plugin_binding,
            )
            source_files.clear()
            source_files.update(model.source_files)
            return prepared

        def execute_fresh(replay_cache_key: str | None) -> dict[str, Any]:
            try:
                initial = author_candidate(prior_failure, initial_prompt_kind)
                published = self._verify_and_publish(
                    request,
                    initial=initial,
                    author_candidate=author_candidate,
                    workspace=workspace,
                    repair_state=repair_state,
                    requirement_ids=requirement_ids,
                    generation=generation,
                    execution_id=execution_id,
                    cancelled=cancelled,
                    deadline=deadline,
                )
                if replay_cache_key is not None:
                    recorded_call_ids = tuple(
                        call_id for model in authoring_models for call_id in model.call_ids
                    )
                    self._replay_cache_store_result(
                        replay_cache_key,
                        published,
                        request_sha256=request.request_sha256,
                        original_call_id=(
                            recorded_call_ids[-1]
                            if recorded_call_ids
                            else (
                                model_reservation_ids[-1]
                                if model_reservation_ids
                                else "recipe-selection:"
                                + (
                                    selected_recipe.bundle.selection_sha256
                                    if selected_recipe is not None
                                    else request.request_sha256
                                )
                            )
                        ),
                    )
                return published
            except GeneratedCadExecutionError as exc:
                combined_usage = tuple(usage for model in authoring_models for usage in model.usage)
                if (
                    any(model.usage_tainted for model in authoring_models)
                    and not exc.model_usage_tainted
                ):
                    raise GeneratedCadExecutionError(
                        str(exc),
                        model_usage=exc.model_usage or combined_usage,
                        model_usage_tainted=True,
                        verification_report=exc.verification_report,
                        capability_limit=exc.capability_limit,
                        repairable=exc.repairable,
                    ) from exc
                raise
            except Exception as exc:
                combined_usage = tuple(usage for model in authoring_models for usage in model.usage)
                raise GeneratedCadExecutionError(
                    f"generated-CAD execution failed with {type(exc).__name__}: {str(exc)[:1_500]}",
                    model_usage=combined_usage,
                    model_usage_tainted=any(model.usage_tainted for model in authoring_models),
                ) from exc

        # Deterministic replay: an attempt with no part-level repair feedback
        # and no capability-gap plugin may reuse a brief this host already
        # authored, verified, and published. A same-generation assembly retry
        # legitimately has a resumed accepted source revision; excluding it
        # here would silently defeat caching precisely when a sibling part made
        # the outer assembly retry.
        # The content-key lock also serializes simultaneous first contact so
        # concurrent generations cannot each return a different sampled result.
        # This makes REPLAY deterministic; it does not make first-contact
        # authoring deterministic -- the first time any brief is seen it is
        # still whatever the model sampled once.
        if not prior_failure and not plugin_mode:
            replay_cache_key = self._replay_transaction_cache_key(
                request,
                prompt_kind=initial_prompt_kind,
                recipe_selection=selected_recipe,
                canonical_state=canonical_state,
            )
            with self._replay_cache_transaction_lock(
                replay_cache_key,
                cancelled=cancelled,
                deadline=deadline,
            ):
                cached = self._replay_cache_lookup(
                    replay_cache_key,
                    expected_request_sha256=request.request_sha256,
                )
                if cached is not None:
                    cached_result, original_call_id = cached
                    audit = getattr(self.router, "audit", None)
                    record_cache_hit = getattr(audit, "record_cache_hit", None)
                    if callable(record_cache_hit):
                        record_cache_hit(
                            cache_key=replay_cache_key,
                            request_sha256=request.request_sha256,
                            original_call_id=original_call_id,
                        )
                    return cached_result
                return execute_fresh(replay_cache_key)
        return execute_fresh(None)

    def _prepare_candidate(
        self,
        request: GeneratedCadRequest,
        result: PartResult,
        *,
        source_path: str,
        model_usage: tuple[ModelUsage, ...],
        cancelled: Any,
        deadline: float,
        rebuild_parameters: Mapping[str, Any] | None = None,
        declared_output_structure: Mapping[str, Any] | None = None,
    ) -> _PreparedGeneratedCad:
        structure = (
            {"expected_solid_count": 1}
            if declared_output_structure is None
            else dict(declared_output_structure)
        )
        expected_solid_count = structure.get("expected_solid_count")
        if (
            set(structure) != {"expected_solid_count"}
            or isinstance(expected_solid_count, bool)
            or not isinstance(expected_solid_count, int)
            or not 1 <= expected_solid_count <= MAX_GENERATED_CAD_BODIES
        ):
            raise GeneratedCadExecutionError(
                "generated output structure declaration is not_verifiable",
                model_usage=model_usage,
                repairable=False,
            )
        if not isinstance(result, PartResult):
            raise GeneratedCadExecutionError(
                "generation loop returned an invalid result",
                model_usage=model_usage,
            )
        if result.verdict is not Verdict.PASS:
            detail = "; ".join(result.failure_reasons) or result.verdict.value
            raise GeneratedCadExecutionError(
                f"generated part did not pass deterministic generation checks: {detail[:1_500]}",
                model_usage=model_usage,
            )
        if not model_usage:
            raise GeneratedCadExecutionError(
                "generated part completed without attributable model usage"
            )
        if result.source is None or result.step_path is None or result.stl_path is None:
            raise GeneratedCadExecutionError(
                "generated part omitted source, STEP, or STL",
                model_usage=model_usage,
            )
        if cancelled is not None and cancelled.is_set():
            raise GeneratedCadExecutionError(
                "generated-CAD execution was canceled",
                model_usage=model_usage,
            )

        run_dir = result.run_dir.resolve(strict=True)
        if self.root not in run_dir.parents or run_dir.is_symlink():
            raise GeneratedCadExecutionError(
                "generation loop output escaped its private root",
                model_usage=model_usage,
            )
        paths: dict[str, Path] = {}
        for kind, raw in (("step", result.step_path), ("stl", result.stl_path)):
            path = raw.resolve(strict=True)
            if run_dir not in path.parents or path.is_symlink() or not path.is_file():
                raise GeneratedCadExecutionError(
                    f"generated {kind.upper()} artifact escaped its run root",
                    model_usage=model_usage,
                )
            paths[kind] = path

        source_bytes = result.source.encode("utf-8")
        source_sha256 = hashlib.sha256(source_bytes).hexdigest()
        try:
            validate_source(result.source, policy="untrusted_recipe")
        except SourcePolicyError as exc:
            raise GeneratedCadExecutionError(
                f"retained generated source failed policy validation: {exc}",
                model_usage=model_usage,
            ) from exc
        attempts = result.evidence.get("attempts")
        executed_sources = (
            [
                item.get("source_sha256")
                for item in attempts
                if isinstance(item, Mapping) and item.get("policy_passed") is True
            ]
            if isinstance(attempts, list) and len(attempts) <= 16
            else []
        )
        if len(executed_sources) != 1 or executed_sources[0] != source_sha256:
            raise GeneratedCadExecutionError(
                "retained source is not bound to the policy-admitted execution attempt",
                model_usage=model_usage,
            )
        try:
            original_bindings = {
                kind: _bounded_regular_file_sha256(path) for kind, path in paths.items()
            }
        except OSError as exc:
            raise GeneratedCadExecutionError(
                f"retained generated artifact is invalid: {exc}",
                model_usage=model_usage,
            ) from exc
        for kind in ("step", "stl"):
            if result.evidence.get(f"{kind}_sha256") != original_bindings[kind][0]:
                raise GeneratedCadExecutionError(
                    f"retained {kind.upper()} artifact changed after generation proof",
                    model_usage=model_usage,
                )
        raw_step_integrity_sha256, raw_step_size = original_bindings["step"]
        reproducible_step_bytes = _step_reproducibility_bytes(
            paths["step"],
            expected_sha256=raw_step_integrity_sha256,
            expected_size=raw_step_size,
        )
        step_reproducibility_sha256 = _step_reproducibility_sha256(
            paths["step"],
            expected_sha256=raw_step_integrity_sha256,
            expected_size=raw_step_size,
        )
        if step_reproducibility_sha256 != raw_step_integrity_sha256:
            reproducible_step_path = run_dir / "reproducible.step"
            descriptor = os.open(
                reproducible_step_path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            try:
                view = memoryview(reproducible_step_bytes)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        raise OSError("short reproducible STEP write")
                    view = view[written:]
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            if _bounded_regular_file_sha256(reproducible_step_path) != (
                step_reproducibility_sha256,
                raw_step_size,
            ):
                raise GeneratedCadExecutionError(
                    "reproducible STEP changed while it was retained",
                    model_usage=model_usage,
                )
            paths["step"] = reproducible_step_path
        published_step_binding = (step_reproducibility_sha256, raw_step_size)
        canonical_stl_path = run_dir / "verified-step-derived.stl"
        verification = self.artifact_verifier(
            paths["step"],
            expected_sha256=published_step_binding[0],
            expected_size_bytes=published_step_binding[1],
            expected_solid_count=expected_solid_count,
            canonical_stl_path=canonical_stl_path,
            timeout_s=max(1, min(60, math.ceil(deadline - time.monotonic()))),
            cancel_probe=(cancelled.is_set if cancelled is not None else None),
            deadline=deadline,
        )
        if not verification.ok:
            raise GeneratedCadExecutionError(
                "generated STEP failed declared-solid-count canonicalization: "
                f"{verification.status}/{verification.error_type}: "
                f"{str(verification.error)[:1_000]}",
                model_usage=model_usage,
            )
        canonical_export = verification.facts.get("exports", {}).get("stl")
        if canonical_export != str(canonical_stl_path):
            raise GeneratedCadExecutionError(
                "contained canonical STL export binding is invalid",
                model_usage=model_usage,
            )
        canonical_sha256, canonical_size = _bounded_regular_file_sha256(canonical_stl_path)
        verified_body_count = verification.facts.get("solid_count")
        if (
            verification.facts.get("canonical_stl_sha256") != canonical_sha256
            or verification.facts.get("canonical_stl_size_bytes") != canonical_size
            or isinstance(verified_body_count, bool)
            or not isinstance(verified_body_count, int)
            or not 1 <= verified_body_count <= MAX_GENERATED_CAD_BODIES
            or verification.facts.get("is_valid") is not True
        ):
            raise GeneratedCadExecutionError(
                "contained canonical STL evidence is invalid",
                model_usage=model_usage,
            )
        paths["stl"] = canonical_stl_path
        hashes = {
            "step": published_step_binding[0],
            "stl": canonical_sha256,
        }
        sizes = {
            "step": published_step_binding[1],
            "stl": canonical_size,
        }
        containment_backend = result.evidence.get("containment_backend")
        if (
            not isinstance(containment_backend, str)
            or not containment_backend
            or len(containment_backend) > 128
            or "\x00" in containment_backend
        ):
            raise GeneratedCadExecutionError(
                "generation loop omitted bounded containment provenance",
                model_usage=model_usage,
            )

        if cancelled is not None and cancelled.is_set():
            raise GeneratedCadExecutionError(
                "generated-CAD execution was canceled",
                model_usage=model_usage,
            )
        candidate_step_size = original_bindings["step"][1]
        construction_parameters = (
            dict(request.to_part_brief(output_root=self.root / "runs").parameters)
            if rebuild_parameters is None
            else dict(rebuild_parameters)
        )
        try:
            declared_witnesses = extract_construction_witnesses(result.source)
            construction_source = construction_source_without_witnesses(result.source)
        except ConstructionWitnessDeclarationError as exc:
            raise GeneratedCadExecutionError(
                f"generated construction witness declaration is malformed: {str(exc)[:1_000]}",
                model_usage=model_usage,
            ) from exc
        construction_record = create_construction_record(
            source=construction_source,
            parameters=construction_parameters,
            artifact_sha256=hashes["step"],
            artifact_size_bytes=candidate_step_size,
            declared_output_structure=structure,
        )
        measured_facts = _portable_verification_facts(verification.facts)
        measured_facts["declared_output_structure"] = dict(structure)
        measured_facts["reproducibility"] = {
            **self._rebuild_proof(
                construction_record=construction_record,
                source=construction_source,
                expected_step_path=paths["step"],
                expected_step_sha256=hashes["step"],
                expected_step_size=candidate_step_size,
                expected_stl_sha256=hashes["stl"],
                expected_stl_size=canonical_size,
                cancelled=cancelled,
                deadline=deadline,
                model_usage=model_usage,
            ),
            "step_integrity_sha256": hashes["step"],
            "step_raw_export_integrity_sha256": raw_step_integrity_sha256,
            "step_reproducibility_sha256": step_reproducibility_sha256,
        }
        record_bytes = construction_record_bytes(construction_record)
        record_sha256 = hashlib.sha256(record_bytes).hexdigest()
        record_path = run_dir / "construction-record.json"
        record_path.write_bytes(record_bytes)
        os.chmod(record_path, 0o600)
        if _bounded_regular_file_sha256(record_path) != (
            record_sha256,
            len(record_bytes),
        ):
            raise GeneratedCadExecutionError(
                "retained construction record changed while it was written",
                model_usage=model_usage,
            )
        paths["construction_record"] = record_path
        hashes["construction_record"] = record_sha256
        sizes["construction_record"] = len(record_bytes)
        measured_facts["construction_record"] = {
            "artifact_sha256": hashes["step"],
            "artifact_reproducibility_sha256": step_reproducibility_sha256,
            "contract_version": CONSTRUCTION_RECORD_CONTRACT_VERSION,
            "sha256": record_sha256,
            "size_bytes": len(record_bytes),
        }
        construction_witness_manifest: Mapping[str, object] | None = None
        if declared_witnesses:
            raw_witness_manifest: dict[str, object] = {
                "artifact_sha256": hashes["step"],
                "construction_record_sha256": record_sha256,
                "contract_version": WITNESS_CONTRACT_VERSION,
                "witnesses": [dict(item) for item in declared_witnesses],
            }
            try:
                validated_witness_manifest = validate_witness_manifest(
                    raw_witness_manifest,
                    expected_artifact_sha256=hashes["step"],
                    expected_construction_record_sha256=record_sha256,
                )
            except WitnessContractError as exc:
                raise GeneratedCadExecutionError(
                    "generated construction witness does not satisfy its locator contract: "
                    f"{str(exc)[:1_000]}",
                    model_usage=model_usage,
                ) from exc
            construction_witness_manifest = raw_witness_manifest
            witness_bytes = witness_manifest_bytes(
                raw_witness_manifest,
                expected_artifact_sha256=hashes["step"],
                expected_construction_record_sha256=record_sha256,
            )
            witness_sha256 = hashlib.sha256(witness_bytes).hexdigest()
            witness_path = run_dir / "construction-witness.json"
            witness_path.write_bytes(witness_bytes)
            os.chmod(witness_path, 0o600)
            if _bounded_regular_file_sha256(witness_path) != (
                witness_sha256,
                len(witness_bytes),
            ):
                raise GeneratedCadExecutionError(
                    "retained construction witness changed while it was written",
                    model_usage=model_usage,
                )
            paths["construction_witness"] = witness_path
            hashes["construction_witness"] = witness_sha256
            sizes["construction_witness"] = len(witness_bytes)
            measured_facts["construction_witness"] = {
                "artifact_sha256": hashes["step"],
                "construction_record_sha256": record_sha256,
                "contract_version": WITNESS_CONTRACT_VERSION,
                "sha256": witness_sha256,
                "size_bytes": len(witness_bytes),
                "witness_count": len(validated_witness_manifest.witnesses),
            }
        return _PreparedGeneratedCad(
            result=result,
            source_path=source_path,
            source_bytes=source_bytes,
            source_files={source_path: source_bytes},
            source_sha256=source_sha256,
            paths=paths,
            hashes=hashes,
            sizes=sizes,
            containment_backend=containment_backend,
            declared_output_structure=dict(structure),
            measured_facts=measured_facts,
            model_usage=model_usage,
            construction_record=construction_record,
            construction_witness_manifest=construction_witness_manifest,
        )

    def _rebuild_proof(
        self,
        *,
        construction_record: Mapping[str, object],
        source: str,
        expected_step_path: Path,
        expected_step_sha256: str,
        expected_step_size: int,
        expected_stl_sha256: str,
        expected_stl_size: int,
        cancelled: Any,
        deadline: float,
        model_usage: tuple[ModelUsage, ...],
    ) -> dict[str, Any]:
        """Replay the emitted record through the verifier-owned sandbox."""

        if cancelled is not None and cancelled.is_set():
            raise GeneratedCadExecutionError(
                "generated-CAD execution was canceled before reproducibility proof",
                model_usage=model_usage,
            )
        replay = replay_construction_record(
            construction_record,
            expected_step_path,
            timeout_s=max(1, min(120, math.ceil(deadline - time.monotonic()))),
            cancel_probe=(cancelled.is_set if cancelled is not None else None),
            deadline=deadline,
            replay_runner=self.reproducibility_runner,
            artifact_verifier=self.artifact_verifier,
        )
        if not replay.admissible:
            nondeterministic = (
                "; generated STEP artifact is nondeterministic across clean rebuilds"
                if replay.outcome == "replay_digest_mismatch"
                else ""
            )
            raise GeneratedCadExecutionError(
                "construction record replay is inadmissible "
                f"({replay.outcome}): {replay.detail or 'could not verify'}"
                f"{nondeterministic}",
                model_usage=model_usage,
            )
        return {
            "canonical_digest_match": replay.canonical_digest_match,
            "claim_verdict": replay.claim_verdict,
            "clean_execution_count": 2,
            "comparison_strength": replay.comparison_strength,
            "hausdorff_distance_mm": replay.hausdorff_distance_mm,
            "hausdorff_tolerance_mm": replay.hausdorff_tolerance_mm,
            "outcome": replay.outcome,
            "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "step_sha256": expected_step_sha256,
            "step_size_bytes": expected_step_size,
            "stl_sha256": expected_stl_sha256,
            "stl_size_bytes": expected_stl_size,
        }

    @staticmethod
    def _verification_model(
        request: GeneratedCadRequest,
        candidate: _PreparedGeneratedCad,
        requirements: Sequence[CheckRequirement],
        *,
        declared_manufacturing_evidence: Mapping[str, object] | None,
        nominated_measurements: Sequence[str] = (),
    ) -> dict[str, Any]:
        witness_path = candidate.paths.get("construction_witness")
        witness_sha256 = candidate.hashes.get("construction_witness")
        return {
            "construction_record_path": str(candidate.paths["construction_record"]),
            "construction_record_sha256": candidate.hashes["construction_record"],
            "construction_witness_path": (str(witness_path) if witness_path is not None else None),
            "construction_witness_sha256": witness_sha256,
            "contract_version": GENERATED_CAD_ARTIFACT_CONTRACT_VERSION,
            "declared_manufacturing_evidence": (
                None
                if declared_manufacturing_evidence is None
                else dict(declared_manufacturing_evidence)
            ),
            "declared_output_structure": dict(candidate.declared_output_structure),
            # Emitted only when the part nominated something. The verifier re-derives the
            # expected check set from `original_brief` alone, and the brief is plain text,
            # so a part that scheduled metrology by nomination has to carry the
            # nominations or the two sets cannot agree. The normalized model is
            # content-addressed, so a key that always appeared would re-identify the 538
            # artifacts already stored.
            **(
                {"nominated_measurements": list(nominated_measurements)}
                if nominated_measurements
                else {}
            ),
            "original_brief": request.brief,
            "step_path": str(candidate.paths["step"]),
            "step_sha256": candidate.hashes["step"],
            "step_size_bytes": candidate.sizes["step"],
            "stl_path": str(candidate.paths["stl"]),
            "stl_sha256": candidate.hashes["stl"],
            "stl_size_bytes": candidate.sizes["stl"],
            "verification_checks": [
                {
                    "check_id": requirement.check_id,
                    "expected": dict(requirement.expected),
                    "kind": requirement.kind,
                    "parameters": {},
                }
                for requirement in requirements
            ],
        }

    def _uses_production_measurement_pipeline(self) -> bool:
        adapter = self.verification_measurements
        return (
            os.environ.get("PYTEST_CURRENT_TEST") is None
            and adapter is not None
            and type(adapter).__module__
            == "agent_orchestrator.verification_adapters"
            and type(adapter).__qualname__ == "ArtifactMeasurementRunner"
        )

    def _retain_production_verification_evidence(
        self,
        *,
        request: GeneratedCadRequest,
        candidate: _PreparedGeneratedCad,
        requirements: Sequence[CheckRequirement],
        declared_manufacturing_evidence: Mapping[str, object] | None,
        nominated_measurements: Sequence[str] = (),
        execution_id: str,
        verification_report: Mapping[str, Any],
    ) -> None:
        """Atomically retain one fresh production measurement and its inputs."""

        if not self._uses_production_measurement_pipeline():
            return
        safe_execution_id = (
            execution_id
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", execution_id)
            else "execution-" + hashlib.sha256(execution_id.encode("utf-8")).hexdigest()[:24]
        )
        evidence_root = self.root / "production-evidence"
        self._reject_symlink_components(evidence_root)
        evidence_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if evidence_root.is_symlink():
            raise GeneratedCadExecutionError("production evidence root is invalid")
        directory_name = f"{safe_execution_id}-{candidate.hashes['step'][:16]}"
        final_root = evidence_root / directory_name
        temporary_root = evidence_root / (
            f".{directory_name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
        )
        temporary_root.mkdir(mode=0o700)

        def retain_file(name: str, source_key: str) -> bytes:
            content = _bounded_regular_file_bytes(
                candidate.paths[source_key],
                expected_sha256=candidate.hashes[source_key],
                expected_size=candidate.sizes[source_key],
            )
            path = temporary_root / name
            descriptor = os.open(
                path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                0o400,
            )
            try:
                view = memoryview(content)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        raise OSError("short production evidence write")
                    view = view[written:]
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            retained_hash, retained_size = _bounded_regular_file_sha256(path)
            if (
                retained_hash != candidate.hashes[source_key]
                or retained_size != candidate.sizes[source_key]
            ):
                raise GeneratedCadExecutionError(
                    f"retained production {source_key} changed identity"
                )
            return content

        retained_names = {
            "step": "artifact.step",
            "stl": "artifact.stl",
            "construction_record": "construction-record.json",
        }
        if "construction_witness" in candidate.paths:
            retained_names["construction_witness"] = "construction-witness.json"
        try:
            for source_key, name in retained_names.items():
                retain_file(name, source_key)
            artifact_model = self._verification_model(
                request,
                candidate,
                requirements,
                declared_manufacturing_evidence=declared_manufacturing_evidence,
                nominated_measurements=nominated_measurements,
            )
            artifact_model.update(
                {
                    "step_path": str(final_root / retained_names["step"]),
                    "stl_path": str(final_root / retained_names["stl"]),
                    "construction_record_path": str(
                        final_root / retained_names["construction_record"]
                    ),
                    "construction_witness_path": (
                        str(final_root / retained_names["construction_witness"])
                        if "construction_witness" in retained_names
                        else None
                    ),
                }
            )
            report_payload = dict(verification_report)
            manifest = {
                "schema_version": "lattice.cad-reliability-production-artifact/1",
                "provenance": {
                    "origin": "production",
                    "pipeline": "GeneratedCadExecutor",
                    "runner": "ArtifactMeasurementRunner",
                },
                "artifact_model": artifact_model,
                "brief_sha256": hashlib.sha256(
                    artifact_model["original_brief"].encode("utf-8")
                ).hexdigest(),
                "requirement_set_sha256": hashlib.sha256(
                    _canonical(artifact_model["verification_checks"])
                ).hexdigest(),
                "verification_report": report_payload,
                "verification_report_sha256": hashlib.sha256(
                    _canonical(report_payload)
                ).hexdigest(),
            }
            manifest_bytes = _canonical(manifest) + b"\n"
            manifest_path = temporary_root / f"{directory_name}.production-artifact.json"
            descriptor = os.open(
                manifest_path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                0o400,
            )
            try:
                view = memoryview(manifest_bytes)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        raise OSError("short production evidence manifest write")
                    view = view[written:]
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            self._fsync_directory(temporary_root)
            try:
                os.rename(temporary_root, final_root)
            except FileExistsError:
                existing = final_root / manifest_path.name
                if existing.read_bytes() != manifest_bytes:
                    raise GeneratedCadExecutionError(
                        "production evidence identity collides with different evidence"
                    )
                for source_key, name in retained_names.items():
                    _bounded_regular_file_bytes(
                        final_root / name,
                        expected_sha256=candidate.hashes[source_key],
                        expected_size=candidate.sizes[source_key],
                    )
            self._fsync_directory(evidence_root)
        finally:
            if temporary_root.exists():
                for child in temporary_root.iterdir():
                    child.unlink(missing_ok=True)
                temporary_root.rmdir()

    def _verify_and_publish(
        self,
        request: GeneratedCadRequest,
        *,
        initial: _PreparedGeneratedCad,
        author_candidate: Callable[[str, PromptKind], _PreparedGeneratedCad],
        workspace: GeneratedEngineeringWorkspace,
        repair_state: RepairStateMachine,
        requirement_ids: tuple[str, ...],
        generation: str,
        execution_id: str,
        cancelled: Any,
        deadline: float,
    ) -> dict[str, Any]:
        capture = self.verification_capture
        inspector = self.verification_inspector
        measurements = self.verification_measurements
        if capture is None or inspector is None or measurements is None:
            raise AssertionError("generated-CAD visual verification adapters are incomplete")
        canonical_state = self._validated_canonical_state(
            request,
            workspace.manifest.design_state,
        )
        declared_manufacturing_evidence = (
            self._declared_manufacturing_evidence_document(
                canonical_state,
                declaration_context=request.brief,
            )
        )
        bind_failure_recorder = getattr(inspector, "with_failure_recorder", None)
        if callable(bind_failure_recorder):
            vision_model_id = str(getattr(inspector, "model_id", "unknown"))

            def record_failure(raw_response: str, diagnostic: str) -> None:
                _record_failed_vision_response(
                    workspace,
                    execution_id=execution_id,
                    model_id=vision_model_id,
                    raw_response=raw_response,
                    diagnostic=diagnostic,
                )

            inspector = bind_failure_recorder(record_failure)
        # THE STATE IS ALREADY IN SCOPE HERE, for the same reason
        # `_terms_settled_by_this_parts_nominations` reads it below rather than taking a
        # threaded argument: a second nomination list arriving by parameter is a second
        # source of one fact, and the two need never agree. `_requirement_set_sha256`
        # derives from this same state through this same helper, so the reuse identity and
        # the scheduled check set cannot describe different measurements.
        nominated_measurements = self._nominated_measurements_for_state(canonical_state)
        raw_required_checks, raw_structural_checks = _generated_verification_requirements(
            request.brief,
            nominated_measurements=nominated_measurements,
        )

        def scope_check(check: CheckRequirement) -> CheckRequirement:
            if check.check_id != ARTIFACT_INTEGRITY_CHECK_ID:
                return check
            scoped = scope_artifact_integrity_check(
                {
                    "check_id": check.check_id,
                    "expected": dict(check.expected),
                    "kind": check.kind,
                },
                initial.declared_output_structure,
            )
            return CheckRequirement(
                check_id=str(scoped["check_id"]),
                expected=dict(scoped["expected"]),
                kind=str(scoped["kind"]),
            )

        required_checks = tuple(scope_check(check) for check in raw_required_checks)
        structural_checks = tuple(scope_check(check) for check in raw_structural_checks)
        all_checks = (*required_checks, *structural_checks)
        current = {"candidate": initial}
        coordinator = self

        class _GeneratedCadReauthor:
            def rewrite(
                self,
                _model: object,
                _brief: str,
                report: Any,
            ) -> ReauthorResult:
                feedback = _repair_feedback(
                    report,
                    source=current["candidate"].result.source or "",
                )
                prompt_kind = (
                    PromptKind.DIMENSIONAL
                    if any(not check.passed for check in report.measured_checks)
                    else PromptKind.VISUAL
                )
                try:
                    candidate = author_candidate(feedback, prompt_kind)
                except GeneratedCadExecutionError as exc:
                    raise GeneratedCadExecutionError(
                        f"generated CAD visual repair failed: {feedback[:1_200]}; {str(exc)[:500]}",
                        model_usage=tuple(report.model_usage) + exc.model_usage,
                        model_usage_tainted=exc.model_usage_tainted,
                        verification_report=report.to_dict(),
                        repairable=exc.repairable,
                    ) from exc
                current["candidate"] = candidate
                return ReauthorResult(
                    model=coordinator._verification_model(
                        request,
                        candidate,
                        all_checks,
                        declared_manufacturing_evidence=declared_manufacturing_evidence,
                        nominated_measurements=nominated_measurements,
                    ),
                    usage=candidate.model_usage,
                )

        loop = CADVerificationLoop(
            capture=_BoundedViewportCapture(
                capture,
                cancelled=cancelled,
                deadline=deadline,
            ),
            inspector=inspector,
            measurements=_BoundedMeasurementRunner(
                measurements,
                cancelled=cancelled,
                deadline=deadline,
            ),
            reauthor=_GeneratedCadReauthor(),
            max_iterations=self.verification_max_iterations,
        )
        report = loop.run(
            brief=request.brief,
            model=self._verification_model(
                request,
                initial,
                all_checks,
                declared_manufacturing_evidence=declared_manufacturing_evidence,
                nominated_measurements=nominated_measurements,
            ),
            required_feature_ids=_requested_visual_feature_ids(
                request.brief,
                # THE SPEC IS ALREADY IN SCOPE HERE. Threading a second,
                # model-authored nomination list through the hashed request
                # would create two sources of the same fact that need never
                # agree -- the drift bug this repository keeps producing.
                _terms_settled_by_this_parts_nominations(canonical_state),
            ),
            required_checks=required_checks,
            structural_checks=structural_checks,
            initial_model_usage=initial.model_usage,
            cancelled=(cancelled.is_set if cancelled is not None else None),
        )
        report = truthful_completion_report(_reconcile_continuity_narrative(report).to_dict())
        report_payload = report.to_dict()
        self._retain_production_verification_evidence(
            request=request,
            candidate=current["candidate"],
            requirements=all_checks,
            declared_manufacturing_evidence=declared_manufacturing_evidence,
            nominated_measurements=nominated_measurements,
            execution_id=execution_id,
            verification_report=report_payload,
        )
        if not report.success:
            coverage_gaps = set(_verification_coverage_gap_details(report))
            blocking_failures = tuple(
                detail
                for detail in _verification_failure_details(report)
                if detail not in coverage_gaps
            )
            if blocking_failures:
                raise GeneratedCadExecutionError(
                    "generated CAD did not pass visual verification: "
                    + "; ".join(explain_blocking_failures(blocking_failures, report)),
                    model_usage=report.model_usage,
                    verification_report=report_payload,
                    repairable=(
                        report.authoring_defect_established
                        and not _has_required_measurement_outage(report)
                    ),
                )
        return self._publish_candidate(
            current["candidate"],
            workspace=workspace,
            repair_state=repair_state,
            requirement_ids=requirement_ids,
            request=request,
            generation=generation,
            execution_id=execution_id,
            model_usage=report.model_usage,
            cancelled=cancelled,
            verification_report=report_payload,
            verification_coverage_incomplete=not report.success,
        )

    @staticmethod
    def _declared_manufacturing_evidence_document(
        canonical_state: UniversalProjectState,
        *,
        declaration_context: str,
    ) -> dict[str, object] | None:
        relevant = _manufacturing_requirement_ids(canonical_state)
        reports = [
            _declared_manufacturing_report(
                record,
                declaration_context=declaration_context,
            )
            for record in canonical_state.spec.requirements
            if record.id in relevant
        ]
        if not reports:
            return None
        verdicts = (
            "verified_wrong",
            "not_attempted",
            "not_verifiable",
            "verified_correct",
        )
        counts_by_scope: dict[str, dict[str, int]] = {}
        for report in reports:
            counts = report.get("counts_by_scope")
            if not isinstance(counts, Mapping):
                raise GeneratedCadExecutionError(
                    "declared manufacturing evidence omitted scope counts"
                )
            for scope, scope_counts in counts.items():
                if not isinstance(scope, str) or not isinstance(scope_counts, Mapping):
                    raise GeneratedCadExecutionError(
                        "declared manufacturing evidence scope counts are invalid"
                    )
                target = counts_by_scope.setdefault(
                    scope,
                    {verdict: 0 for verdict in verdicts},
                )
                for verdict in verdicts:
                    count = scope_counts.get(verdict)
                    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                        raise GeneratedCadExecutionError(
                            "declared manufacturing evidence verdict count is invalid"
                        )
                    target[verdict] += count
        return {
            "schema": "lattice.workspace-manufacturing-evidence/v1",
            "records": reports,
            "counts_by_scope": {
                scope: counts_by_scope[scope] for scope in sorted(counts_by_scope)
            },
        }

    @classmethod
    def _write_declared_manufacturing_evidence(
        cls,
        workspace: GeneratedEngineeringWorkspace,
        canonical_state: UniversalProjectState,
        *,
        declaration_context: str,
    ) -> None:
        document = cls._declared_manufacturing_evidence_document(
            canonical_state,
            declaration_context=declaration_context,
        )
        if document is None:
            return
        path = workspace.root / "evidence/manufacturing.json"
        content = _canonical(document) + b"\n"
        if path.read_bytes() == content:
            return
        workspace._begin_operation("record-declared-manufacturing-evidence")
        workspace._write_atomic(path, content)
        workspace._commit(workspace.manifest)

    @staticmethod
    def _nominated_measurement_verdicts(
        canonical_state: UniversalProjectState,
        *,
        measured_facts: Mapping[str, Any],
        verification_report: Mapping[str, Any] | None,
    ) -> tuple[dict[str, Any], tuple[str, ...], frozenset[str]]:
        """Hold every nominated measurement against the artifact.

        Returns the requirements a measurement PROVED, and the failures that must
        block. A nomination says the host knows how to settle this requirement; it is
        not itself evidence. If the nominated number disagrees, or never arrived, the
        requirement is NOT credited -- otherwise nominating a measurement would be a
        way to earn a pass without taking one, which is a worse false-green than the
        regexes it replaces, because it looks rigorous.

        Deterministic: no model call. Nominations were settled at planning time and
        persist on the record.
        """

        records = [
            record
            for record in canonical_state.spec.requirements
            if record.mandatory and _nominated_measurement(record) is not None
        ]
        inapplicable: list[tuple[str, str]] = []
        if not records:
            return {}, (), frozenset()
        try:
            from design_planner.typed_requirements import (
                _bound_detail,
                bound_is_satisfied,
                facts_view,
                unproduced_measurement_reason,
            )
        except ImportError:
            return {}, ()
        facts = facts_view(measured_facts, verification_report)
        proven: dict[str, Any] = {}
        failures: list[str] = []
        for record in records:
            nomination = _nominated_measurement(record)
            assert nomination is not None
            path = str(nomination["path"])
            measured = facts
            for segment in path.split("."):
                measured = (
                    measured.get(segment) if isinstance(measured, Mapping) else None
                )
                if measured is None:
                    break
            if measured is None or isinstance(measured, bool) or not isinstance(
                measured, (int, float)
            ):
                # THE GENERAL RULE, mirroring the typed binder exactly. A CONDITIONAL
                # measurement whose feature this part lacks makes the requirement
                # inapplicable, not failed: nobody erred, nothing was proven, and
                # blocking would refuse a correct part for lacking a feature nobody
                # required of it. An UNCONDITIONAL measurement that is absent is a real
                # gap and still blocks.
                #
                # The two layers must agree here or a part passes one and fails the
                # other -- `test_the_gate_and_the_typed_binder_agree_on_availability`.
                if _requirement_is_inapplicable(nomination, facts):
                    # A FEATURE SOMEONE ASKED FOR CANNOT EXCUSE ITSELF BY BEING ABSENT.
                    #
                    # The rule below is right for a measurement nobody required: a solid
                    # part has no wall, so a minimum-wall nomination is genuinely
                    # inapplicable and must not block. Deleting that behaviour once
                    # dropped publication from 6/7 to 4/10.
                    #
                    # It is wrong for an ALLOCATED FEATURE. There the allocator asked for
                    # the feature, and the precondition is unmet precisely BECAUSE the
                    # feature is missing: `largest_hole_diameter` is conditional on
                    # `hole_count >= 1`, so omitting the bore disables the bore's own
                    # check. The requirement proves itself by not being built.
                    #
                    # Measured 2026-08-02 before this branch existed: a mandatory 20 mm
                    # bore against a plain block with `hole_count = 0` produced
                    # `coverage_incomplete False`, `coverage_classes ()`,
                    # `measurements pass`, and no limitation naming the bore. The
                    # authoring prompt already promises the opposite -- "A feature absent
                    # from your geometry fails its measurement even when the overall
                    # envelope is correct" -- so the gate was contradicting its own
                    # instructions to the author.
                    #
                    # `getattr` rather than attribute access: a record may predate this
                    # field, and only a record that DECLARES itself an allocated feature
                    # earns the stricter reading. A host constraint keeps the rule below.
                    if getattr(record, "requirement_type", "") == "allocated_feature":
                        failures.append(
                            f"requirement {record.id} required a feature this part does "
                            f"not have: nominated {path}, whose precondition is unmet "
                            "because the feature is absent"
                        )
                        continue
                    inapplicable.append(
                        (
                            record.id,
                            f"requirement {record.id} nominated {path}, which needs "
                            "a feature this part does not have",
                        )
                    )
                    continue
                # Still blocking, and deliberately so: the planner said exactly how
                # to prove this and the host produced no number. What changes is
                # that the reader is told WHY. A measurement routine that declined
                # already recorded its reason ("fewer than two coplanar, parallel
                # holes establish no pattern plane"), and without it "no measurement
                # was produced" reads as a host defect when it is usually a
                # nomination pointed at a routine this part cannot satisfy.
                reason = unproduced_measurement_reason(path, verification_report)
                failures.append(
                    f"requirement {record.id} nominated {path} and no measurement "
                    "was produced"
                    + (f": {reason}" if reason else "")
                )
                continue
            stated = nomination.get("value")
            if not isinstance(stated, (int, float)) or isinstance(stated, bool):
                failures.append(
                    f"requirement {record.id} nominated {path} without a value to "
                    "compare"
                )
                continue
            comparison = str(nomination.get("comparison") or "equals")
            tolerance = nomination.get("tolerance_mm")
            tolerance = (
                float(tolerance)
                if isinstance(tolerance, (int, float))
                and not isinstance(tolerance, bool)
                else 0.0
            )
            # ONE COMPARISON RULE, READ BY BOTH LAYERS. This used to compare bare while
            # the typed binder allowed the kernel-noise floor, so a part landing exactly
            # on its envelope was credited by one layer and refused by the other.
            agrees = bound_is_satisfied(
                float(measured),
                float(stated),
                comparison,
                unit=str(nomination.get("unit") or ""),
                tolerance_mm=tolerance,
            )
            if agrees:
                proven[record.id] = nomination
            else:
                # `%g` renders 59.0000002 and 59 identically, which is how a refusal came
                # to read "measured 40 against a maximum of 40" in a live run. The binder
                # already solved that; this reads the same builder rather than keeping a
                # second copy of the formatting.
                bound_name = {"at_least": "minimum", "at_most": "maximum"}.get(comparison)
                if bound_name is not None:
                    detail = _bound_detail(bound_name, float(measured), float(stated))
                else:
                    detail = (
                        f"measured {float(measured):g} against {float(stated):g}"
                    )
                failures.append(
                    f"requirement {record.id} nominated {path}: {detail}"
                )
        if inapplicable:
            _TYPED_PROOF_LOGGER.info(
                "%d requirement(s) nominated a measurement this part cannot have: %s",
                len(inapplicable),
                "; ".join(message for _, message in inapplicable),
            )
        return (
            proven,
            tuple(failures),
            frozenset(requirement_id for requirement_id, _ in inapplicable),
        )

    @staticmethod
    def _publication_checks(
        request: GeneratedCadRequest,
        candidate: _PreparedGeneratedCad,
        *,
        canonical_state: UniversalProjectState,
        verification_report: Mapping[str, Any] | None,
        verification_coverage_incomplete: bool = False,
    ) -> tuple[
        dict[str, CheckStatus],
        tuple[str, ...],
        tuple[_GeneratedRequirementVerification, ...],
        bool,
        tuple[str, ...],
        dict[str, Any],
    ]:
        checks = dict(_GENERATED_PUBLICATION_CHECKS)
        scope = _GeneratedRequirementScope.from_brief(request.brief)
        claim_coverage = _QuantitativeClaimCoverage.from_report(
            request.brief,
            verification_report,
        )
        unverified_quantitative_requirements = claim_coverage.unverified_requirements(request.brief)
        unmatched_requirement_quantity_records = tuple(
            record
            for record in getattr(canonical_state.spec, "unresolved_questions", ())
            if getattr(record, "conflict_type", None) == "unmatched_requirement_quantity"
        )
        limitations: list[str] = []
        requirement_verifications = tuple(
            _generated_requirement_verification(
                record,
                declaration_context=request.brief,
                calculation_inputs=_calculation_inputs_for_requirement(
                    record,
                    canonical_state,
                ),
                claim_coverage=claim_coverage,
                observed_min_wall_mm=_measured_minimum_wall_mm(candidate.measured_facts),
            )
            for record in canonical_state.spec.requirements
            if record.mandatory
        )
        # Every nominated measurement is now taken and compared. A nomination made the
        # requirement CREDITABLE; only the comparison makes it CREDITED.
        measurement_proven, measurement_failures, measurement_inapplicable = (
            GeneratedCadExecutor._nominated_measurement_verdicts(
                canonical_state,
                measured_facts=candidate.measured_facts,
                verification_report=verification_report,
            )
        )
        if measurement_failures:
            checks["measurements"] = CheckStatus.UNSUPPORTED
            limitations.extend(measurement_failures)
        # A proven nomination clears only its exact number in nearby semantic
        # context. It must not clear a whole class: proving one of two bores does
        # not prove the other.
        if measurement_proven:
            proven_measurement_facts = tuple(
                (
                    claim_coverage._semantic_tokens(
                        record.original_wording,
                        nomination.get("measurement"),
                        nomination.get("kind"),
                        nomination.get("path"),
                    ),
                    claim_coverage._numeric_values(nomination.get("value")),
                    None,
                )
                for record in canonical_state.spec.requirements
                if record.mandatory
                and (nomination := measurement_proven.get(record.id)) is not None
            )
            claim_coverage = replace(
                claim_coverage,
                proven_measurement_facts=proven_measurement_facts,
            )
            # PROVING SOMETHING MAY REMOVE A COVERAGE CLASS. IT MAY NEVER ADD ONE.
            #
            # Masking is character-based while the residual classifier is
            # phrase-based, so masking one number out of a recognised multi-number
            # phrase destroys the phrase and its siblings resurface as loose
            # scalars. Measured 2026-08-02 on the classifier directly:
            #
            #   "overall 101.6 x 76.2 x 50.8 mm"  -> ()
            #   "overall       x 76.2 x 50.8 mm"  -> ('unit-bearing-scalar',)
            #   "overall       x      x      mm"  -> ()
            #
            # So an allocator that nominated ONE axis of a stated envelope, and
            # PROVED it, downgraded the part -- while nominating none of them, or
            # all three, published it. Measuring more made the reported coverage
            # worse.
            #
            # Fixing this inside the masking or the classifier both mean treating a
            # partially masked envelope as covered, which would clear the two axes
            # nobody measured. That is a false green, and a worse defect than the
            # one being fixed.
            #
            # The intersection states the honest rule instead: a proven measurement
            # can only clear claims. Anything the unproven pass did not flag was
            # already covered by another mechanism -- the envelope is credited from
            # structured parameters, not from this text scan -- and a proof cannot
            # un-cover it.
            baseline_unverified = unverified_quantitative_requirements
            unverified_quantitative_requirements = tuple(
                item
                for item in claim_coverage.unverified_requirements(request.brief)
                if item in baseline_unverified
            )

        if verification_report is None:
            checks["visual"] = CheckStatus.NOT_EVALUATED
            limitations.append("independent canonical render and vision evidence is missing")
        else:
            # The caller parses the full report through truthful_completion_report
            # before reaching publication; PASS here means all declared visual and
            # measurement checks in that immutable report passed.
            checks["visual"] = CheckStatus.PASS

        if scope.analyses_required:
            analysis_verifications = tuple(
                verification
                for verification in requirement_verifications
                if verification.analysis_dispatch is not None
            )
            analysis_statuses = {
                verification.analysis_dispatch.status
                for verification in analysis_verifications
                if verification.analysis_dispatch is not None
            }
            if analysis_verifications and all(
                verification.supported
                and verification.analysis_dispatch is not None
                and verification.analysis_dispatch.status == "verified_correct"
                for verification in analysis_verifications
            ):
                checks["analyses"] = CheckStatus.PASS
            elif "verified_wrong" in analysis_statuses:
                checks["analyses"] = CheckStatus.FAIL
                checks["calculations"] = CheckStatus.FAIL
                limitations.append(
                    "a unit-bound engineering calculation executed but failed its "
                    "independent computational cross-check"
                )
            else:
                checks["analyses"] = CheckStatus.UNSUPPORTED
                limitations.append(
                    "the brief requires an engineering analysis whose exact labelled "
                    "inputs were not available to an installed calculation service"
                )
        if scope.mass_properties_required or scope.standards_review_required:
            checks["analyses"] = CheckStatus.UNSUPPORTED
            if scope.mass_properties_required:
                limitations.append(
                    "material-backed mass properties require a governed material "
                    "record and density evidence"
                )
            if scope.standards_review_required:
                limitations.append(
                    "standards compliance requires applicable controlled content "
                    "and qualified review evidence"
                )

        solid_count = candidate.measured_facts.get("solid_count")
        if scope.assembly_required or solid_count != 1:
            checks["assembly"] = CheckStatus.UNSUPPORTED
            if candidate.project_runtime is None:
                limitations.append(
                    "the single-part compatibility runner produced no governed "
                    "mates, configuration coverage, or interference evidence"
                )
            else:
                limitations.append(
                    "all authored part modules were independently built and "
                    "hash-bound, but mate and interference obligations remain "
                    "explicitly UNVERIFIED"
                )

        if scope.manufacturing_required:
            manufacturing_requirement_ids = _manufacturing_requirement_ids(canonical_state)
            declaration_requirement_ids = {
                record.id
                for record in canonical_state.spec.requirements
                if record.mandatory
                and record.id in manufacturing_requirement_ids
                and _declares_material_or_process(record)
            }
            # Manufacturing relevance and declaration scope are different facts. A
            # geometry requirement may be relevant to fabrication, but declaration
            # evidence applies only to records that declare a material or process.
            # Measurement failures remain blocking under the measurement check; they
            # must not also become missing declarations.
            declaration_verifications = tuple(
                verification
                for verification in requirement_verifications
                if verification.requirement_id in declaration_requirement_ids
            )
            # The gap is named first and applied afterwards, so the coverage-gap
            # downgrade below keeps the precedence it always had: it must soften
            # EVERY non-PASS manufacturing outcome, not just some of them.
            manufacturing_gap: str | None = None
            if not manufacturing_requirement_ids:
                # The brief states a material or process and no mandatory
                # requirement carries it. That claim was dropped between brief and
                # requirements, so there is nothing to hold evidence against -- and
                # a dropped claim must be named, not silently satisfied.
                manufacturing_gap = (
                    "the brief states a material, process or manufacturing "
                    "constraint that no mandatory requirement records, so no "
                    "declaration exists to hold evidence against"
                )
            elif not declaration_verifications:
                # Every requirement whose wording matched was settled by a
                # measurement and declared nothing, so no material or process was
                # ever declared. The check stays at its NOT_REQUIRED default: that
                # asserts nothing was verified, which is honest, where PASS would
                # assert a declaration nobody made.
                pass
            elif all(
                verification.supported
                and verification.evidence_type == DECLARED_MATERIAL_PROCESS_SCOPE
                and verification.verification_method == DECLARED_FROM_BRIEF_METHOD
                for verification in declaration_verifications
            ):
                checks["manufacturing"] = CheckStatus.PASS
            else:
                # Name the requirements. The bare sentence gave a reader three
                # possibilities and no way to tell which, on a part that may carry
                # twenty requirements.
                manufacturing_gap = (
                    "manufacturing declarations are absent, contradictory, or require "
                    "evidence beyond declared material/process provenance: "
                    + ", ".join(
                        sorted(
                            f"{verification.requirement_id} "
                            f"({verification.evidence_type or 'no evidence type'} "
                            f"via {verification.verification_method})"
                            for verification in declaration_verifications
                            if not (
                                verification.supported
                                and verification.evidence_type
                                == DECLARED_MATERIAL_PROCESS_SCOPE
                                and verification.verification_method
                                == DECLARED_FROM_BRIEF_METHOD
                            )
                        )
                    )
                )
            if manufacturing_gap is not None:
                if verification_coverage_incomplete:
                    # Per the §64 ruling a claim no verifier observed stays visible
                    # and uncredited while the part publishes as PRELIMINARY. That
                    # applied to every non-PASS outcome here before and still does.
                    limitations.append(
                        "material or process declaration evidence was not attempted "
                        "and remains visible but uncredited"
                    )
                else:
                    checks["manufacturing"] = CheckStatus.UNSUPPORTED
                    limitations.append(manufacturing_gap)

        blocking_claim_failures = tuple(
            failure
            for failure in claim_coverage.blocking_failures
            if not (
                verification_coverage_incomplete
                and failure == f"{ACKNOWLEDGED_GAP_CHECK_ID}=not_attempted"
            )
        )
        if blocking_claim_failures:
            checks["measurements"] = CheckStatus.UNSUPPORTED
            limitations.extend(
                f"measurement assertion {failure}" for failure in blocking_claim_failures
            )

        # A claim with no targeted observation is a COVERAGE GAP, not a defect:
        # nothing was measured and found wrong. Per the §64 ruling it must stay
        # visible and uncredited while the part still publishes -- downgraded to
        # PRELIMINARY, never asserted as verified. Measurements that RAN AND
        # FAILED are handled above and must keep blocking.
        # An INAPPLICABLE measurement belongs in this same bucket. The nomination
        # could not be taken at all -- a solid part has no wall -- so nothing was
        # measured and found wrong, which is the exact condition described above.
        # Measurements that RAN AND FAILED are excluded by construction: they land
        # in `measurement_failures`, set `checks["measurements"]` to UNSUPPORTED,
        # and refuse at `_refuses_before_publication` before the requested status is
        # ever consulted, so this cannot launder a real failure into a downgrade.
        #
        # Without this the run requests VERIFIED_FOR_STATED_REQUIREMENTS for a part
        # carrying a requirement that provably cannot be measured, which turns on
        # `strict_bindings` in the publication gate and refuses the part outright.
        coverage_incomplete = bool(
            unverified_quantitative_requirements
            or verification_coverage_incomplete
            or measurement_inapplicable
            or unmatched_requirement_quantity_records
        )
        # NAME THE CLAUSE, NOT ONLY ITS ID.
        #
        # This line first said "requirement host-constraint-010e5ba1d367c972... nominated
        # a measurement this part cannot have". Measured on bench-e2: eight preliminary
        # manifests each carry one to three such limitations, and every one identifies
        # the unsettled obligation by an opaque digest. A reader opening the artifact to
        # learn WHY it was downgraded gets a hash.
        #
        # P1.3 asked for exactly this: the coverage classes say "unit-bearing-scalar"
        # where a reader needs the clause. The same is true one level down.
        #
        # The wording is already on the record, so this reads it rather than storing a
        # second copy. The id is kept because it is what joins this limitation to the
        # requirement in design state.
        wording_by_id = {
            record.id: record.original_wording
            for record in canonical_state.spec.requirements
        }
        for requirement_id in sorted(measurement_inapplicable):
            wording = str(wording_by_id.get(requirement_id) or "").strip()
            named = f" ({wording})" if wording else ""
            limitations.append(
                f"requirement {requirement_id}{named} nominated a measurement this part "
                "cannot have, so it stays visible and uncredited rather than verified"
            )
        limitations.extend(
            str(record.summary)
            for record in unmatched_requirement_quantity_records
            if str(getattr(record, "summary", "")).strip()
        )
        if unverified_quantitative_requirements:
            limitations.append(
                "artifact-only verification measured the overall envelope or "
                "generic integrity, but did not measure every stated pitch, bore, "
                "feature count, fastener size, or other quantitative constraint"
            )
        if verification_coverage_incomplete:
            limitations.append(
                "one or more declared claims had no verifier observation and remain "
                "visible but uncredited"
            )

        limitations.extend(
            f"requirement {verification.requirement_id}: {verification.limitation}"
            for verification in requirement_verifications
            if not verification.supported and verification.limitation is not None
        )
        return (
            checks,
            tuple(dict.fromkeys(limitations)),
            requirement_verifications,
            coverage_incomplete,
            tuple(dict.fromkeys(unverified_quantitative_requirements)),
            # WHICH REQUIREMENTS A MEASUREMENT ACTUALLY SETTLED.
            #
            # `_GeneratedRequirementVerification.supported` means only that an evidence
            # METHOD exists -- a nomination was made. It is returned True on the mere
            # existence of that nomination, before anything is measured. Publication
            # then persists PASS evidence for every supported verification, so a
            # requirement whose measurement never ran collected credit it had not
            # earned. The typed layer already pins the opposite, verbatim at
            # `test_typed_requirements.py:1130` -- "Not blocking is not the same as
            # passing", proven == 0, publishable False.
            #
            # Carrying this out lets the evidence writer ask the second question. It is
            # deliberately not a new field on the verification: those are two different
            # facts and collapsing them into one flag is what caused this.
            dict(measurement_proven),
        )

    def _publish_candidate(
        self,
        candidate: _PreparedGeneratedCad,
        *,
        workspace: GeneratedEngineeringWorkspace,
        repair_state: RepairStateMachine,
        requirement_ids: tuple[str, ...],
        request: GeneratedCadRequest,
        generation: str,
        execution_id: str,
        model_usage: tuple[ModelUsage, ...],
        cancelled: Any,
        verification_report: Mapping[str, Any] | None = None,
        verification_coverage_incomplete: bool = False,
    ) -> dict[str, Any]:
        if not model_usage:
            raise GeneratedCadExecutionError(
                "generated part completed without attributable model usage"
            )
        if cancelled is not None and cancelled.is_set():
            raise GeneratedCadExecutionError(
                "generated-CAD execution was canceled before publication",
                model_usage=model_usage,
            )
        if candidate.workspace_revision_id is None:
            raise GeneratedCadExecutionError(
                "generated candidate is not bound to a persisted workspace revision",
                model_usage=model_usage,
            )
        result = candidate.result
        canonical_state = self._validated_canonical_state(
            request,
            workspace.manifest.design_state,
        )
        canonical_graph_hash = canonical_state.graph.canonical_hash()
        revisions = {record.revision_id: record for record in workspace.source_revisions}
        pending = revisions.get(candidate.workspace_revision_id)
        if pending is None:
            raise GeneratedCadExecutionError(
                "persisted generated candidate revision is missing",
                model_usage=model_usage,
            )
        if candidate.plugin_binding is not None:
            registry, _writer = self._tool_plugin_registry(
                workspace,
                execution_id=execution_id,
            )
            try:
                registry.resolve(
                    candidate.plugin_binding.plugin_id,
                    candidate.plugin_binding.plugin_hash,
                )
            except ToolPluginError as exc:
                raise GeneratedCadExecutionError(
                    f"generated ToolPlugin is no longer accepted: {exc}",
                    model_usage=model_usage,
                ) from exc
        self._write_declared_manufacturing_evidence(
            workspace,
            canonical_state,
            declaration_context=request.brief,
        )
        (
            checks,
            limitations,
            requirement_verifications,
            coverage_incomplete,
            coverage_classes,
            measurement_proven,
        ) = self._publication_checks(
            request,
            candidate,
            canonical_state=canonical_state,
            verification_report=verification_report,
            verification_coverage_incomplete=verification_coverage_incomplete,
        )
        if (
            tuple(verification.requirement_id for verification in requirement_verifications)
            != requirement_ids
        ):
            raise GeneratedCadExecutionError(
                "canonical requirement verification bindings changed identity",
                model_usage=model_usage,
            )
        artifact_hashes = _workspace_artifact_hashes(candidate)
        blocking_checks = tuple(
            (name, status)
            for name, status in sorted(checks.items())
            if status not in {CheckStatus.PASS, CheckStatus.NOT_REQUIRED}
        )
        supported_verifications = tuple(
            verification for verification in requirement_verifications if verification.supported
        )
        # PRELIMINARY asserts nothing about verification, so an unmeasured
        # constraint cannot be laundered into a verified claim by publishing.
        # Strictly additive: cases that already published stay VERIFIED (§64
        # blessed publishing with uncredited requirements). Only claims with no
        # targeted quantitative measurement or verifier observation become
        # PRELIMINARY rather than a refusal.
        requested_publication_status = (
            PublicationStatus.PRELIMINARY
            if coverage_incomplete
            else PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS
        )
        if _refuses_before_publication(
            blocking_checks=blocking_checks,
            supported_verifications=supported_verifications,
        ):
            diagnostics = (
                tuple(
                    f"DIAG-publication-{name}-{status.value}"
                    for name, status in blocking_checks
                )
                or ("DIAG-publication-requirement-evidence-unsupported",)
            )
            unverified_requirement_ids = set(requirement_ids)
            capability_limit = _capability_limit_mapping(
                repair_state.capability_limit(
                    failed_requirement_ids=set(),
                    unverified_requirement_ids=unverified_requirement_ids,
                    blocking_diagnostic_ids=diagnostics,
                    safe_partial_artifacts=True,
                )
            )
            self._write_repair_checkpoint(
                workspace,
                repair_state=repair_state,
                requirement_ids=requirement_ids,
                request=request,
                execution_id=execution_id,
                phase="publication-capability-limit",
                source_revision_id=candidate.workspace_revision_id,
                completed_nodes=(
                    "author-generated-source",
                    "execute-contained-cad",
                    "freeze-generated-artifacts",
                    *(
                        ("execute-generated-project",)
                        if candidate.project_runtime is not None
                        else ()
                    ),
                    "verify-generated-source",
                ),
                blocked_nodes=("approve-publication",),
                diagnostics=diagnostics,
                artifact_hashes=artifact_hashes,
                plugin_binding=candidate.plugin_binding,
                result=capability_limit,
            )
            detail = (
                "; ".join(limitations)
                or ", ".join(f"{name}={status.value}" for name, status in blocking_checks)
                # Reachable only when every check passed and no requirement recorded
                # a limitation, which leaves the count itself as the whole reason.
                or (
                    f"none of the {len(requirement_verifications)} mandatory "
                    "requirements has a supported evidence method, so the "
                    "publication would credit nothing"
                )
            )
            raise GeneratedCadExecutionError(
                f"generated-CAD reached a truthful capability limit before publication: {detail}",
                model_usage=model_usage,
                verification_report=verification_report,
                capability_limit=capability_limit,
            )
        try:
            publishable_revision = workspace.record_source_candidate(
                dict(candidate.source_files),
                SourceCandidateMetadata(
                    prompt_identity=pending.prompt_identity,
                    prompt_version=pending.prompt_version,
                    model_identity=authoring_model_id(),
                    purpose=(
                        "promote the independently verified generated-CAD "
                        "implementation for evidence-bound publication"
                    ),
                    source_policy=ValidationOutcome.PASS,
                    compile=ValidationOutcome.PASS,
                    execution=ValidationOutcome.PASS,
                    tests=ValidationOutcome.PASS,
                    artifacts=ValidationOutcome.PASS,
                    evidence=ValidationOutcome.PASS,
                    requirements_expected_to_change=requirement_ids,
                    preserve_requirements=requirement_ids,
                    artifact_hashes=artifact_hashes,
                    parent_revision_id=pending.revision_id,
                ),
            )
            evidence_outputs = {
                _workspace_artifact_id("step", candidate.hashes["step"]): (
                    candidate.hashes["step"]
                ),
                _workspace_artifact_id("stl", candidate.hashes["stl"]): (candidate.hashes["stl"]),
            }
            verification_report_sha256: str | None = None
            if verification_report is not None:
                verification_report_bytes = _canonical(dict(verification_report))
                verification_report_sha256 = hashlib.sha256(verification_report_bytes).hexdigest()
                verification_artifact_id = _workspace_artifact_id(
                    "verification", verification_report_sha256
                )
                workspace.record_artifact(
                    verification_artifact_id,
                    verification_report_bytes,
                    artifact_type="verification",
                    media_type="application/json",
                    metadata={"method": "independent-cad-verification"},
                )
                evidence_outputs[verification_artifact_id] = verification_report_sha256
            canonical_requirements = {
                record.id: record
                for record in canonical_state.spec.requirements
                if record.mandatory
            }
            canonical_criteria: dict[str, list[object]] = {}
            for criterion in canonical_state.spec.verification_criteria:
                if criterion.mandatory:
                    canonical_criteria.setdefault(
                        criterion.requirement_id,
                        [],
                    ).append(criterion)
            workspace_evidence_records: list[WorkspaceEvidenceRecord] = []
            publication_evidence_records: list[PublicationEvidenceRecord] = []
            publication_requirement_rules: list[RequirementEvidenceRule] = []
            for verification in requirement_verifications:
                if not verification.supported:
                    # Keep the requirement in canonical design state, but omit
                    # any credit-bearing rule or evidence. The workspace report
                    # deterministically records it as not_verifiable and
                    # fully_satisfied=false.
                    continue
                if (
                    str(verification.evidence_type or "").startswith("measurement:")
                    and verification.requirement_id not in measurement_proven
                ):
                    # NOT BLOCKING IS NOT PASSING.
                    #
                    # The typed layer's own words, pinned at
                    # `test_typed_requirements.py:1130`: an inapplicable requirement
                    # earns `proven == 0`, and alone it is `publishable False`.
                    # `supported` says only that a measurement was NOMINATED; it is
                    # returned True before anything is measured. Writing PASS evidence
                    # off that flag credits a requirement whose measurement never ran.
                    #
                    # This does NOT block. A solid part with no wall still publishes --
                    # removing that once dropped publication from 6/7 to 4/10. It only
                    # withholds the credit, which is exactly the distinction the two
                    # publication paths had collapsed.
                    #
                    # The RULE is still emitted, and dropping it was a defect. Design
                    # state projects a credit-bearing rule for every requirement whose
                    # measurement was NOMINATED (`_design_state_for`, which runs before
                    # the build and cannot know what will be proven), and publication
                    # requires `tuple(candidate.requirements) == tuple(expected_rules)`
                    # (generated_workspace.py:2797). Omitting the rule here made the two
                    # disagree and refused the part for "publication requirements differ
                    # from persisted design state". Emitting it makes them agree BY
                    # CONSTRUCTION, so the equality guard stays fully in force rather
                    # than being weakened to accommodate this case.
                    #
                    # Only INAPPLICABLE requirements reach here. The other state this
                    # guard once covered -- nominated, applicable, no measurement
                    # produced -- appends to `measurement_failures`, which sets
                    # `checks["measurements"] = UNSUPPORTED` above and refuses at
                    # `_refuses_before_publication` before publication is attempted.
                    #
                    # A rule with no PASS evidence is safe here because an inapplicable
                    # measurement now forces PRELIMINARY, and `strict_bindings` is False
                    # outside the verified statuses, so neither
                    # `requirement-binding-incomplete` nor `requirement-unverified`
                    # fires (publication.py:369, 420-433, 470).
                    inapplicable_criteria = tuple(
                        sorted(
                            canonical_criteria.get(verification.requirement_id, ()),
                            key=lambda item: item.id,
                        )
                    )
                    publication_requirement_rules.append(
                        RequirementEvidenceRule(
                            requirement_id=verification.requirement_id,
                            accepted_evidence_types=(verification.evidence_type,),
                            accepted_methods=(verification.verification_method,),
                            required_input_hashes=(
                                hashlib.sha256(
                                    _canonical(
                                        canonical_requirements[
                                            verification.requirement_id
                                        ].model_dump(mode="json")
                                    )
                                ).hexdigest(),
                                *(
                                    hashlib.sha256(
                                        _canonical(item.model_dump(mode="json"))
                                    ).hexdigest()
                                    for item in inapplicable_criteria
                                ),
                            ),
                            required_criterion_ids=tuple(
                                item.id for item in inapplicable_criteria
                            ),
                        )
                    )
                    continue
                if verification.evidence_type is None:
                    raise AssertionError("supported requirement omitted its evidence type")
                requirement_record = canonical_requirements[verification.requirement_id]
                criteria = tuple(
                    sorted(
                        canonical_criteria.get(
                            verification.requirement_id,
                            (),
                        ),
                        key=lambda item: item.id,
                    )
                )
                if not criteria:
                    raise WorkspaceError(
                        "publishable requirement lacks a canonical verification criterion"
                    )
                requirement_definition_hash = hashlib.sha256(
                    _canonical(requirement_record.model_dump(mode="json"))
                ).hexdigest()
                criterion_definition_hashes = {
                    f"verification-criterion:{criterion.id}": (
                        hashlib.sha256(_canonical(criterion.model_dump(mode="json"))).hexdigest()
                    )
                    for criterion in criteria
                }
                analysis_dispatch = verification.analysis_dispatch
                if analysis_dispatch is not None:
                    if (
                        analysis_dispatch.status != "verified_correct"
                        or analysis_dispatch.receipt is None
                    ):
                        raise AssertionError(
                            "non-passing analysis dispatch reached PASS evidence persistence"
                        )
                    receipt = analysis_dispatch.receipt
                    producer = "lattice-engineering-calculation-registry"
                    tool = receipt.tool_id
                    tool_version = receipt.tool_version
                    evidence_input_hashes = {
                        "calculation-input": receipt.input_hash,
                        "canonical-design-graph": canonical_graph_hash,
                        "canonical-project-state": canonical_state.state_hash,
                        "request": request.request_sha256,
                        "requirement-definition": requirement_definition_hash,
                        **criterion_definition_hashes,
                    }
                    evidence_output_hashes = {
                        "calculation-output": receipt.output_hash,
                        "calculation-receipt": receipt.receipt_hash,
                    }
                    units = ",".join(
                        f"{label['output_id']}={label['display_units']}"
                        for label in analysis_dispatch.output_labels
                    )
                    evidence_limitations = tuple(receipt.limitations)
                    payload = {
                        "analysis_dispatch": analysis_dispatch.model_dump(mode="json"),
                        "calculation_receipt": receipt.model_dump(mode="json"),
                        "criterion_ids": [criterion.id for criterion in criteria],
                        "evidence_protocol": (
                            "exact requirement, criterion, source quantity, units, "
                            "calculation input/output, method, cross-check, and receipt-hash binding"
                        ),
                        "input_labels": analysis_dispatch.input_labels,
                        "output_labels": analysis_dispatch.output_labels,
                        "publication_checks": {
                            name: status.value for name, status in sorted(checks.items())
                        },
                        "receipt_hash": receipt.receipt_hash,
                        "requirement_id": verification.requirement_id,
                        "verification_method": verification.verification_method,
                    }
                else:
                    producer = "lattice-generated-cad-host"
                    tool = "cad-generated-part-verifier"
                    tool_version = GENERATED_CAD_ARTIFACT_CONTRACT_VERSION
                    evidence_input_hashes = {
                        "canonical-design-graph": canonical_graph_hash,
                        "canonical-project-state": canonical_state.state_hash,
                        "request": request.request_sha256,
                        "requirement-definition": requirement_definition_hash,
                        "source": candidate.source_sha256,
                        **criterion_definition_hashes,
                        **(
                            {}
                            if candidate.plugin_binding is None
                            else {
                                "tool-plugin": (
                                    candidate.plugin_binding.plugin_hash.removeprefix("sha256:")
                                )
                            }
                        ),
                    }
                    evidence_output_hashes = evidence_outputs
                    units = "mm"
                    evidence_limitations = ()
                    payload = {
                        "measured_facts": dict(candidate.measured_facts),
                        "publication_checks": {
                            name: status.value for name, status in sorted(checks.items())
                        },
                        "evidence_protocol": (
                            "exact requirement and criterion binding; "
                            "source-policy admission, contained CAD "
                            "execution, independent STEP import, topology "
                            "validation, canonical STL derivation, "
                            "requirement-targeted dimensional checks when "
                            "declared, byte-identical clean rebuild, "
                            "artifact hashing, canonical rendering, and "
                            "independent vision inspection"
                        ),
                        "criterion_ids": [criterion.id for criterion in criteria],
                        "requirement_id": verification.requirement_id,
                        "verification_method": verification.verification_method,
                        "verification_report_sha256": verification_report_sha256,
                    }
                # `evidence_limitations` is THIS record's caveat and is deliberately
                # not named `limitations`. That name belongs to the publication-level
                # list unpacked from `_publication_checks`, which the part manifest
                # writes as `publication_limitations`. Rebinding it here overwrote the
                # publication fact with whatever the last evidence record carried --
                # normally () -- so every published manifest reported no limitations
                # at all, including parts correctly downgraded to PRELIMINARY with a
                # named coverage gap. Measured 2026-08-02.
                workspace_evidence = workspace.record_evidence(
                    WorkspaceEvidenceRecord(
                        evidence_type=verification.evidence_type,
                        producer=producer,
                        tool=tool,
                        tool_version=tool_version,
                        method=verification.verification_method,
                        requirement_ids=(verification.requirement_id,),
                        revision_id=publishable_revision.revision_id,
                        status=WorkspaceEvidenceStatus.PASS,
                        input_hashes=evidence_input_hashes,
                        output_hashes=evidence_output_hashes,
                        units=units,
                        limitations=evidence_limitations,
                        payload=payload,
                    )
                )
                if workspace_evidence.evidence_id is None:
                    raise AssertionError("persisted evidence must have an identifier")
                workspace_evidence_records.append(workspace_evidence)
                publication_evidence_records.append(
                    PublicationEvidenceRecord(
                        evidence_id=workspace_evidence.evidence_id,
                        evidence_type=workspace_evidence.evidence_type,
                        producer=workspace_evidence.producer,
                        producer_kind=EvidenceProducerKind.ENGINEERING_TOOL,
                        tool_id=workspace_evidence.tool,
                        tool_version=workspace_evidence.tool_version,
                        input_hashes=tuple(
                            workspace_evidence.input_hashes[key]
                            for key in sorted(workspace_evidence.input_hashes)
                        ),
                        output_hashes=tuple(
                            workspace_evidence.output_hashes[key]
                            for key in sorted(workspace_evidence.output_hashes)
                        ),
                        units=workspace_evidence.units,
                        method=workspace_evidence.method,
                        timestamp=workspace_evidence.timestamp or "",
                        requirement_ids=workspace_evidence.requirement_ids,
                        criterion_ids=tuple(criterion.id for criterion in criteria),
                        result=EvidenceResult.PASS,
                        revision_id=publishable_revision.revision_id,
                        limitations=workspace_evidence.limitations,
                    )
                )
                publication_requirement_rules.append(
                    RequirementEvidenceRule(
                        requirement_id=verification.requirement_id,
                        accepted_evidence_types=(verification.evidence_type,),
                        accepted_methods=(verification.verification_method,),
                        required_input_hashes=(
                            requirement_definition_hash,
                            *(
                                criterion_definition_hashes[key]
                                for key in sorted(criterion_definition_hashes)
                            ),
                        ),
                        required_criterion_ids=tuple(criterion.id for criterion in criteria),
                    )
                )
            publication_candidate = PublicationCandidate(
                candidate_id=(
                    "candidate-" + publishable_revision.revision_id.removeprefix("revision-")
                ),
                revision_id=publishable_revision.revision_id,
                checks=checks,
                requirements=tuple(publication_requirement_rules),
                evidence=tuple(publication_evidence_records),
                artifact_hashes=artifact_hashes,
            )
            preview = PublicationGate().evaluate(
                publication_candidate,
                requested_status=requested_publication_status,
            )
            if not preview.allowed:
                raise WorkspaceError(
                    "publication gate blocked candidate: " + ",".join(preview.blocking_reasons)
                )
            if cancelled is not None and cancelled.is_set():
                raise GeneratedCadExecutionError(
                    "generated-CAD execution was canceled before source acceptance",
                    model_usage=model_usage,
                )
            accepted = workspace.accept_source_candidate(
                publishable_revision.revision_id,
                evidence_ids=tuple(
                    record.evidence_id
                    for record in workspace_evidence_records
                    if record.evidence_id is not None
                ),
            )
            if accepted.revision_id != publication_candidate.revision_id:
                raise AssertionError("accepted revision identity changed")
            if cancelled is not None and cancelled.is_set():
                raise GeneratedCadExecutionError(
                    "generated-CAD execution was canceled before publication",
                    model_usage=model_usage,
                )
            decision = workspace.publish_candidate(
                publication_candidate,
                requested_status=requested_publication_status,
            )
        except (WorkspaceError, ValueError) as exc:
            raise GeneratedCadExecutionError(
                f"generated-CAD publication gate rejected the candidate: {exc}",
                model_usage=model_usage,
                verification_report=(
                    dict(verification_report) if verification_report is not None else None
                ),
            ) from exc
        if not getattr(decision, "allowed", False):
            raise GeneratedCadExecutionError(
                "generated-CAD publication gate returned a blocked decision",
                model_usage=model_usage,
            )
        accepted_source_hash = file_map_hash(workspace.source_files())
        supported_requirement_ids = frozenset(
            verification.requirement_id
            for verification in requirement_verifications
            if verification.supported
        )
        if supported_requirement_ids and not repair_state.passing_requirement_ids:
            repair_state.accept_verified_baseline(
                revision_hash=accepted_source_hash,
                passing_requirement_ids=supported_requirement_ids,
            )
        elif (
            repair_state.passing_requirement_ids
            and repair_state.accepted_revision_hash != accepted_source_hash.removeprefix("sha256:")
        ):
            raise GeneratedCadExecutionError(
                "generated-CAD verified source diverged from its persisted repair lineage",
                model_usage=model_usage,
            )
        self._write_repair_checkpoint(
            workspace,
            repair_state=repair_state,
            requirement_ids=requirement_ids,
            request=request,
            execution_id=execution_id,
            phase="publication-approved",
            source_revision_id=accepted.revision_id,
            completed_nodes=(
                "author-generated-source",
                "execute-contained-cad",
                "freeze-generated-artifacts",
                *(("execute-generated-project",) if candidate.project_runtime is not None else ()),
                "verify-generated-source",
                "approve-publication",
            ),
            artifact_hashes=artifact_hashes,
            plugin_binding=candidate.plugin_binding,
        )
        if cancelled is not None and cancelled.is_set():
            raise GeneratedCadExecutionError(
                "generated-CAD execution was canceled before artifact publication",
                model_usage=model_usage,
            )
        workspace_root_hash = workspace.verify()
        published_construction_record = construction_record_bytes(candidate.construction_record)
        construction_record_sha256 = hashlib.sha256(published_construction_record).hexdigest()
        if (
            _bounded_regular_file_bytes(
                candidate.paths["construction_record"],
                expected_sha256=construction_record_sha256,
                expected_size=candidate.sizes["construction_record"],
            )
            != published_construction_record
        ):
            raise GeneratedCadExecutionError(
                "retained construction record differs from its publication payload",
                model_usage=model_usage,
            )
        published_construction_witness: bytes | None = None
        if candidate.construction_witness_manifest is not None:
            try:
                validate_witness_manifest(
                    candidate.construction_witness_manifest,
                    expected_artifact_sha256=candidate.hashes["step"],
                    expected_construction_record_sha256=construction_record_sha256,
                )
            except WitnessContractError as exc:
                raise GeneratedCadExecutionError(
                    "generated construction witness bindings changed before publication: "
                    f"{str(exc)[:1_000]}",
                    model_usage=model_usage,
                ) from exc
            published_construction_witness = witness_manifest_bytes(
                candidate.construction_witness_manifest,
                expected_artifact_sha256=candidate.hashes["step"],
                expected_construction_record_sha256=construction_record_sha256,
            )
            if (
                _bounded_regular_file_bytes(
                    candidate.paths["construction_witness"],
                    expected_sha256=candidate.hashes["construction_witness"],
                    expected_size=candidate.sizes["construction_witness"],
                )
                != published_construction_witness
            ):
                raise GeneratedCadExecutionError(
                    "retained construction witness differs from its publication payload",
                    model_usage=model_usage,
                )
        manifest = {
            "brief_hash": result.brief_hash,
            "canonical_graph_sha256": canonical_graph_hash,
            "canonical_state_sha256": canonical_state.state_hash,
            "canonical_state_revision_id": canonical_state.spec.revision_id,
            "containment_backend": candidate.containment_backend,
            "construction_record": {
                "contract_version": CONSTRUCTION_RECORD_CONTRACT_VERSION,
                "sha256": construction_record_sha256,
                "size_bytes": len(published_construction_record),
                "step_sha256": candidate.hashes["step"],
            },
            "contract_version": GENERATED_CAD_ARTIFACT_CONTRACT_VERSION,
            "measured_facts": dict(candidate.measured_facts),
            "publication_gate_manifest_sha256": decision.manifest_hash,
            "publication_status": decision.requested_status.value,
            "publication_limitations": list(limitations),
            "coverage_classes": list(coverage_classes),
            "plugin_hashes": (
                [] if candidate.plugin_binding is None else [candidate.plugin_binding.plugin_hash]
            ),
            "request_sha256": request.request_sha256,
            "source_sha256": candidate.source_sha256,
            "step_sha256": candidate.hashes["step"],
            "step_reproducibility_sha256": candidate.measured_facts[
                "reproducibility"
            ]["step_reproducibility_sha256"],
            "stl_sha256": candidate.hashes["stl"],
            "verdict": result.verdict.value,
            "workspace_id": workspace.manifest.workspace_id,
            "workspace_revision_id": accepted.revision_id,
            "workspace_root_sha256": workspace_root_hash,
        }
        if published_construction_witness is not None:
            manifest["construction_witness"] = {
                "construction_record_sha256": construction_record_sha256,
                "contract_version": WITNESS_CONTRACT_VERSION,
                "sha256": hashlib.sha256(published_construction_witness).hexdigest(),
                "size_bytes": len(published_construction_witness),
                "step_sha256": candidate.hashes["step"],
            }
        if verification_report is not None:
            manifest["verification_report"] = dict(verification_report)
        manifest_bytes = _canonical(manifest) + b"\n"
        if cancelled is not None and cancelled.is_set():
            raise GeneratedCadExecutionError(
                "generated-CAD execution was canceled during artifact publication",
                model_usage=model_usage,
            )
        try:
            step_bytes = _bounded_regular_file_bytes(
                candidate.paths["step"],
                expected_sha256=candidate.hashes["step"],
                expected_size=candidate.sizes["step"],
            )
            stl_bytes = _bounded_regular_file_bytes(
                candidate.paths["stl"],
                expected_sha256=candidate.hashes["stl"],
                expected_size=candidate.sizes["stl"],
            )
            batch = (
                ArtifactBatchItem(
                    kind="part_ir",
                    media_type="application/json",
                    content=manifest_bytes,
                    generation=generation,
                    suffix=".json",
                ),
                ArtifactBatchItem(
                    kind="script",
                    media_type="text/x-python",
                    content=candidate.source_bytes,
                    generation=generation,
                    suffix=".py",
                ),
                ArtifactBatchItem(
                    kind="construction_record",
                    media_type="application/json",
                    content=published_construction_record,
                    generation=generation,
                    suffix=".json",
                ),
                *(
                    ()
                    if published_construction_witness is None
                    else (
                        ArtifactBatchItem(
                            kind="construction_witness",
                            media_type="application/json",
                            content=published_construction_witness,
                            generation=generation,
                            suffix=".json",
                        ),
                    )
                ),
                ArtifactBatchItem(
                    kind="step",
                    media_type="model/step",
                    content=step_bytes,
                    generation=generation,
                    suffix=".step",
                ),
                ArtifactBatchItem(
                    kind="stl",
                    media_type="model/stl",
                    content=stl_bytes,
                    generation=generation,
                    suffix=".stl",
                ),
            )
            published = self.artifact_store.publish_batch(
                batch,
                cancelled=(cancelled.is_set if cancelled is not None else None),
            )
        except GeneratedCadExecutionError:
            raise
        except Exception as exc:
            raise GeneratedCadExecutionError(
                "generated-CAD atomic artifact publication failed with "
                f"{type(exc).__name__}: {str(exc)[:1_000]}",
                model_usage=model_usage,
                verification_report=(
                    dict(verification_report) if verification_report is not None else None
                ),
            ) from exc
        if len(published) != len(batch):
            raise GeneratedCadExecutionError(
                "generated-CAD atomic artifact publisher returned an incomplete set",
                model_usage=model_usage,
                verification_report=(
                    dict(verification_report) if verification_report is not None else None
                ),
            )
        references = [reference.to_mapping() for reference in published]
        output: dict[str, Any] = {
            "artifact_count": len(references),
            "execution_provenance": {
                "brief_hash": result.brief_hash,
                "canonical_graph_sha256": canonical_graph_hash,
                "canonical_state_sha256": canonical_state.state_hash,
                "canonical_state_revision_id": canonical_state.spec.revision_id,
                "containment_backend": candidate.containment_backend,
                "execution_id": execution_id,
                "logical_generation": generation,
                "model_usage": [item.to_dict() for item in model_usage],
                "request_sha256": request.request_sha256,
                "schema_version": 1,
                "source_sha256": candidate.source_sha256,
                "workspace_id": workspace.manifest.workspace_id,
                "workspace_revision_id": accepted.revision_id,
                "workspace_root_sha256": workspace_root_hash,
            },
            "result_artifact_id": references[0]["id"],
            "status": "success",
            "tool_id": "cad.generated_part",
            "warnings": [],
        }
        if verification_report is not None:
            output["verification_report"] = dict(verification_report)
        return {
            "output": output,
            "artifacts": references,
            "events": [],
        }


__all__ = [
    "GENERATED_CAD_ARTIFACT_CONTRACT_VERSION",
    "GENERATED_CAD_CONTRACT_VERSION",
    "GENERATED_CAD_OPT_IN_PREFIX",
    "GENERATED_CAD_MAX_PARALLEL_PARTS",
    "GeneratedCadExecutionError",
    "GeneratedCadExecutor",
    "GeneratedCadPartJob",
    "GeneratedCadRequest",
    "GeneratedCadRequestError",
    "is_generated_cad_opt_in",
]
