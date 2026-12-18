use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Deserializer, Serialize};
use serde_json::{Map, Value};

const MAX_ENGINEERING_PROGRAM_RECORDS: usize = 1_024;
const MAX_ENGINEERING_PROGRAM_STRING_CHARS: usize = 2_048;
const MAX_ENGINEERING_PROGRAM_ID_CHARS: usize = 160;
const MAX_PROJECTED_PROGRAM_ROWS: usize = 16;
const MAX_PROJECTED_LIMITATIONS: usize = 8;
const ENGINEERING_PROGRAM_CONTRACT_ID: &str = "lattice.engineering-program";
const ENGINEERING_PROGRAM_LIFECYCLE: &[&str] = &[
    "need",
    "stakeholder_requirements",
    "concept_of_operations",
    "system_requirements",
    "architecture_definition",
    "concept_design",
    "preliminary_design",
    "detailed_design",
    "analysis_and_simulation",
    "prototype_realization",
    "verification",
    "validation",
    "production_release",
    "operation_and_sustainment",
    "retirement_and_disposal",
];
const ENGINEERING_TRUTH_STATES: &[&str] = &[
    "deterministic",
    "solver",
    "physical",
    "visual",
    "estimated",
    "assumed",
    "failed",
    "blocked",
    "unsupported",
    "specialist_authority",
];

/// Canonical universal project document.
///
/// Rust deliberately retains the complete JSON value instead of duplicating
/// Python's engineering schema. This preserves extensions from newer schema
/// producers while still rejecting an unrelated payload at the HTTP boundary.
#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(transparent)]
pub struct UniversalProjectDocument(Value);

impl UniversalProjectDocument {
    pub fn as_value(&self) -> &Value {
        &self.0
    }

    pub fn into_value(self) -> Value {
        self.0
    }

    /// Return the bounded native engineering-program view when the additive
    /// root is present. Deserialization has already validated every projected
    /// field, so this recomputation cannot fail for a live document.
    pub fn engineering_program(&self) -> Option<EngineeringProgramProjection> {
        project_engineering_program(&self.0)
            .expect("validated UniversalProjectDocument engineering_program")
    }
}

/// A read-only, server-verified release-authority projection.
///
/// This is deliberately separate from the mutable engineering-program JSON:
/// embedded authority records never create native release authority.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct VerifiedReleaseAuthorityProjection {
    pub baseline: ReleaseBaselineProjection,
    pub authority_status: ReleaseAuthorityStatus,
    pub authorization: Option<ReleaseAuthorizationProjection>,
    pub audit: ReleaseAuditProjection,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ReleaseAuthorityStatus {
    Reviewing,
    Authorized,
    Withdrawn,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ReleaseBaselineProjection {
    pub project_id: String,
    pub state_id: String,
    pub generation: String,
    pub revision_id: String,
    pub state_hash: String,
    pub reviewed_generation_state_hash: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ReleaseAuthorizationProjection {
    pub id: String,
    pub authorization_hash: String,
    pub project_id: String,
    pub revision_id: String,
    pub reviewed_generation_id: String,
    pub reviewed_generation_state_hash: String,
    pub verified_state_id: String,
    pub verified_state_hash: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ReleaseAuditProjection {
    pub authorization_id: Option<String>,
    pub authorization_hash: Option<String>,
    pub authorization_generation: Option<String>,
    pub withdrawal_id: Option<String>,
    pub withdrawal_hash: Option<String>,
    pub withdrawal_generation: Option<String>,
    pub authorization_origin: Option<ReleaseAuditOriginProjection>,
    pub withdrawal_origin: Option<ReleaseAuditOriginProjection>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ReleaseAuditOriginProjection {
    pub generation: String,
    pub parent_generation: Option<String>,
    pub state_hash: String,
    pub created_at: String,
}

/// Bounded read-only projection of independently verified competency awards.
/// Engineering-program assessments are intentionally not folded into this view.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct VerifiedCompetencyAuthorityProjection {
    pub run_id: String,
    pub baseline: ReleaseBaselineProjection,
    pub subjects_truncated: bool,
    pub subjects: Vec<VerifiedCompetencySubjectProjection>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct VerifiedCompetencySubjectProjection {
    pub subject_id: String,
    pub verified_gap_count: u64,
    pub authority_generation: Option<String>,
    pub authority_state_hash: Option<String>,
    pub active_awards: Vec<CompetencyAwardProjection>,
    pub award_history: Vec<CompetencyAwardHistoryProjection>,
    pub trust_policy_hash: String,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct CompetencyAwardProjection {
    pub id: String,
    pub subject_id: String,
    pub competency_id: String,
    pub level: u64,
    pub award_hash: String,
    pub origin: ReleaseAuditOriginProjection,
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct CompetencyAwardHistoryProjection {
    pub award: CompetencyAwardProjection,
    pub withdrawal: Option<CompetencyWithdrawalProjection>,
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct CompetencyWithdrawalProjection {
    pub id: String,
    pub award_id: String,
    pub withdrawal_hash: String,
    pub origin: ReleaseAuditOriginProjection,
}

impl<'de> Deserialize<'de> for VerifiedCompetencyAuthorityProjection {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        project_verified_competency_authority(&Value::deserialize(deserializer)?)
            .map_err(serde::de::Error::custom)
    }
}

impl VerifiedCompetencyAuthorityProjection {
    pub fn validate_run_baseline(&self, run: &RunRecord) -> Result<(), String> {
        if self.run_id != run.id {
            return Err("competency authority run_id does not match run".into());
        }
        VerifiedReleaseAuthorityProjection {
            baseline: self.baseline.clone(),
            authority_status: ReleaseAuthorityStatus::Reviewing,
            authorization: None,
            audit: ReleaseAuditProjection {
                authorization_id: None,
                authorization_hash: None,
                authorization_generation: None,
                withdrawal_id: None,
                withdrawal_hash: None,
                withdrawal_generation: None,
                authorization_origin: None,
                withdrawal_origin: None,
            },
        }
        .validate_run_baseline(run)
    }
}

impl<'de> Deserialize<'de> for VerifiedReleaseAuthorityProjection {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        let value = Value::deserialize(deserializer)?;
        project_verified_release_authority(&value).map_err(serde::de::Error::custom)
    }
}

impl VerifiedReleaseAuthorityProjection {
    /// Refuse a server authority result if it does not match identity fields
    /// pinned on the durable run record. The server may omit pins for older
    /// runs; every pin it does publish must match exactly.
    pub fn validate_run_baseline(&self, run: &RunRecord) -> Result<(), String> {
        validate_pinned_run_id(
            run,
            "universal_project_id",
            &self.baseline.state_id,
            "release_authority.baseline.state_id",
        )?;
        validate_pinned_run_id(
            run,
            "universal_generation",
            &self.baseline.generation,
            "release_authority.baseline.generation",
        )?;
        validate_pinned_run_id(
            run,
            "universal_revision_id",
            &self.baseline.revision_id,
            "release_authority.baseline.revision_id",
        )?;
        validate_pinned_run_digest(
            run,
            "universal_state_hash",
            &self.baseline.state_hash,
            "release_authority.baseline.state_hash",
        )
    }
}

impl<'de> Deserialize<'de> for UniversalProjectDocument {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        let value = Value::deserialize(deserializer)?;
        let object = value
            .as_object()
            .ok_or_else(|| serde::de::Error::custom("universal project must be an object"))?;
        if object.get("contract_id").and_then(Value::as_str)
            != Some("lattice.universal-mechanical-engineering-project")
        {
            return Err(serde::de::Error::custom(
                "universal project contract_id is incompatible",
            ));
        }
        let major = object
            .get("contract_version")
            .and_then(Value::as_str)
            .and_then(|version| version.split('.').next());
        if major != Some("1") || !object.contains_key("spec") || !object.contains_key("graph") {
            return Err(serde::de::Error::custom(
                "universal project contract version or roots are incompatible",
            ));
        }
        project_engineering_program(&value).map_err(serde::de::Error::custom)?;
        Ok(Self(value))
    }
}

/// Bounded, display-safe engineering-program projection.
///
/// The canonical JSON remains authoritative and lossless in
/// [`UniversalProjectDocument`]. These rows intentionally cap native UI work
/// while retaining total counts for disclosure.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct EngineeringProgramProjection {
    pub program_id: String,
    pub project_id: String,
    pub revision_id: String,
    pub lifecycle: Vec<LifecycleCheckpointProjection>,
    pub lifecycle_total: usize,
    pub work_packages: Vec<WorkPackageProjection>,
    pub work_package_total: usize,
    pub requirement_graph: RequirementGraphProjection,
    pub analysis_graph: AnalysisGraphProjection,
    pub product_definition_graph: ProductDefinitionGraphProjection,
    pub claim_evidence_graph: ClaimEvidenceGraphProjection,
    pub competency: CompetencyProjection,
    pub capabilities: CapabilityRegistryProjection,
    pub notebook_actions: Vec<NotebookActionProjection>,
    pub notebook_action_total: usize,
    pub risks: Vec<RiskProjection>,
    pub risk_total: usize,
    pub configurations: Vec<ConfigurationProjection>,
    pub configuration_total: usize,
    pub release_boundaries: Vec<ReleaseBoundaryProjection>,
    pub release_boundary_total: usize,
    pub authority_record_total: usize,
    pub invalidations: Vec<ProgramInvalidationProjection>,
    pub invalidation_total: usize,
    pub stale_record_count: usize,
    pub checkpoint_counts: CheckpointCountProjection,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct LifecycleCheckpointProjection {
    pub id: String,
    pub stage: String,
    pub sequence: u64,
    pub status: String,
    pub entry_criteria_count: usize,
    pub exit_criteria_count: usize,
    pub required_evidence_count: usize,
    pub authority_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct WorkPackageProjection {
    pub id: String,
    pub title: String,
    pub stage: String,
    pub status: String,
    pub task_count: usize,
    pub dependency_count: usize,
    pub competency_count: usize,
    pub risk_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct RequirementGraphProjection {
    pub id: String,
    pub requirement_count: usize,
    pub requirement_node_count: usize,
    pub dependency_link_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct AnalysisGraphProjection {
    pub id: String,
    pub task_count: usize,
    pub task_node_count: usize,
    pub claim_count: usize,
    pub dependency_link_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ProductDefinitionGraphProjection {
    pub id: String,
    pub node_count: usize,
    pub edge_count: usize,
    pub interface_count: usize,
    pub parameter_count: usize,
    pub artifact_count: usize,
    pub configuration_count: usize,
    pub dependency_link_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ClaimEvidenceGraphProjection {
    pub id: String,
    pub claim_count: usize,
    pub passed_claim_count: usize,
    pub stale_claim_count: usize,
    pub evidence_binding_count: usize,
    pub current_evidence_binding_count: usize,
    pub dependency_link_count: usize,
    pub truth_state_counts: BTreeMap<String, usize>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct CompetencyProjection {
    pub graph_id: String,
    pub taxonomy_id: String,
    pub taxonomy_version: String,
    pub requirements: Vec<CompetencyRequirementProjection>,
    pub requirement_total: usize,
    pub assessment_total: usize,
    pub gap_total: u64,
    pub unmet_requirement_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct CompetencyRequirementProjection {
    pub id: String,
    pub task_id: String,
    pub competency_id: String,
    pub required_level: u64,
    /// A level asserted by mutable engineering-program data, never an award.
    pub program_declared_assessed_level: Option<u64>,
    pub gap: u64,
    pub rationale: String,
    pub risk_driver_count: usize,
    pub matched_signal_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct CapabilityRegistryProjection {
    pub id: String,
    pub registry_version: String,
    pub captured_at: String,
    pub source_registry_hash: String,
    pub records: Vec<CapabilityProjection>,
    pub record_total: usize,
    pub available_count: usize,
    pub acquisition_request_count: usize,
    pub limitation_total: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct CapabilityProjection {
    pub id: String,
    pub capability_key: String,
    pub version: String,
    pub availability: String,
    pub acquisition_mode: String,
    pub acquisition_source: String,
    pub acquired_at: String,
    pub approval_required: bool,
    pub acquisition_requested: bool,
    pub limitations: Vec<String>,
    pub limitation_total: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct NotebookActionProjection {
    pub id: String,
    pub sequence: u64,
    pub created_at: String,
    pub author: String,
    pub entry_type: String,
    pub text: String,
    pub limitation_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct RiskProjection {
    pub id: String,
    pub description: String,
    pub likelihood: String,
    pub severity: String,
    pub owner: String,
    pub status: String,
    pub mitigation_count: usize,
    pub dependency_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ConfigurationProjection {
    pub id: String,
    pub name: String,
    pub baseline: String,
    pub status: String,
    pub parent_configuration_id: Option<String>,
    pub fingerprint: String,
    pub node_count: usize,
    pub parameter_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ReleaseBoundaryProjection {
    pub id: String,
    pub kind: String,
    /// A workflow label from mutable engineering-program data, never authority.
    pub program_declared_status: String,
    pub configuration_count: usize,
    pub mandatory_requirement_count: usize,
    pub claim_count: usize,
    pub authority_count: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ProgramInvalidationProjection {
    pub id: String,
    pub reason: String,
    pub prior_revision_id: String,
    pub new_revision_id: String,
    pub created_at: String,
    pub changed_count: usize,
    pub stale_descendant_count: usize,
    pub carried_evidence_count: usize,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
pub struct CheckpointCountProjection {
    pub completed: usize,
    pub not_applicable: usize,
    pub completed_partial: usize,
    pub blocked: usize,
    pub refused: usize,
    pub executed: usize,
    pub reused: usize,
    pub pending: usize,
    pub unknown: usize,
}

fn project_engineering_program(
    root: &Value,
) -> Result<Option<EngineeringProgramProjection>, String> {
    let root = value_object(root, "universal project")?;
    let Some(program_value) = root.get("engineering_program") else {
        return Ok(None);
    };
    let program = value_object(program_value, "engineering_program")?;
    let contract_id = required_id(program, "contract_id", "engineering_program")?;
    if contract_id != ENGINEERING_PROGRAM_CONTRACT_ID {
        return Err("engineering_program contract_id is incompatible".into());
    }
    let contract_version = required_id(program, "contract_version", "engineering_program")?;
    if contract_version.split('.').next() != Some("1") {
        return Err("engineering_program contract_version is incompatible".into());
    }
    let program_id = required_id(program, "program_id", "engineering_program")?;
    let project_id = required_id(program, "project_id", "engineering_program")?;
    let revision_id = required_id(program, "revision_id", "engineering_program")?;

    let (lifecycle, checkpoint_counts) = project_lifecycle(program)?;
    let work_package_values = required_array(program, "work_packages", "engineering_program")?;
    let mut work_packages = Vec::new();
    for (index, value) in work_package_values.iter().enumerate() {
        let label = format!("engineering_program.work_packages[{index}]");
        let record = value_object(value, &label)?;
        let projected = WorkPackageProjection {
            id: required_id(record, "id", &label)?,
            title: required_text(record, "title", &label)?,
            stage: required_id(record, "stage", &label)?,
            status: required_id(record, "status", &label)?,
            task_count: string_array_count(record, "task_ids", &label)?,
            dependency_count: string_array_count(record, "dependency_work_package_ids", &label)?,
            competency_count: string_array_count(record, "required_competency_ids", &label)?,
            risk_count: string_array_count(record, "risk_ids", &label)?,
        };
        if work_packages.len() < MAX_PROJECTED_PROGRAM_ROWS {
            work_packages.push(projected);
        }
    }

    let requirement_graph = project_requirement_graph(program)?;
    let analysis_graph = project_analysis_graph(program)?;
    let product_definition_graph = project_product_definition_graph(program)?;
    let claim_evidence_graph = project_claim_evidence_graph(program)?;
    let competency = project_competency(program)?;
    let capabilities = project_capabilities(program)?;
    let (notebook_actions, notebook_action_total) = project_notebook(program)?;
    let (risks, risk_total) = project_risks(program)?;
    let (configurations, configuration_total) = project_configurations(program)?;
    let authority = project_authority(program)?;
    let authority_record_total = authority.len();
    let (release_boundaries, release_boundary_total) = project_releases(program, &authority)?;
    let (invalidations, invalidation_total) = project_invalidations(program)?;
    let stale_record_count =
        string_array_count(program, "stale_record_ids", "engineering_program")?;

    Ok(Some(EngineeringProgramProjection {
        program_id,
        project_id,
        revision_id,
        lifecycle_total: lifecycle.len(),
        lifecycle,
        work_package_total: work_package_values.len(),
        work_packages,
        requirement_graph,
        analysis_graph,
        product_definition_graph,
        claim_evidence_graph,
        competency,
        capabilities,
        notebook_actions,
        notebook_action_total,
        risks,
        risk_total,
        configurations,
        configuration_total,
        release_boundaries,
        release_boundary_total,
        authority_record_total,
        invalidations,
        invalidation_total,
        stale_record_count,
        checkpoint_counts,
    }))
}

fn project_lifecycle(
    program: &Map<String, Value>,
) -> Result<
    (
        Vec<LifecycleCheckpointProjection>,
        CheckpointCountProjection,
    ),
    String,
> {
    let values = required_array(program, "lifecycle_checkpoints", "engineering_program")?;
    if values.len() != ENGINEERING_PROGRAM_LIFECYCLE.len() {
        return Err("engineering_program lifecycle_checkpoints must contain 15 stages".into());
    }
    let mut rows = Vec::with_capacity(values.len());
    let mut counts = CheckpointCountProjection::default();
    for (index, value) in values.iter().enumerate() {
        let label = format!("engineering_program.lifecycle_checkpoints[{index}]");
        let record = value_object(value, &label)?;
        let stage = required_id(record, "stage", &label)?;
        if stage != ENGINEERING_PROGRAM_LIFECYCLE[index] {
            return Err(format!("{label}.stage is out of canonical order"));
        }
        let sequence = required_u64(record, "sequence", &label)?;
        if sequence != (index + 1) as u64 {
            return Err(format!("{label}.sequence is out of canonical order"));
        }
        let status = required_id(record, "status", &label)?;
        match status.as_str() {
            "completed" => counts.completed += 1,
            "not_applicable" => counts.not_applicable += 1,
            "completed_partial" => counts.completed_partial += 1,
            "blocked" => counts.blocked += 1,
            "refused" => counts.refused += 1,
            "executed" => counts.executed += 1,
            "reused" => counts.reused += 1,
            "pending" => counts.pending += 1,
            _ => counts.unknown += 1,
        }
        rows.push(LifecycleCheckpointProjection {
            id: required_id(record, "id", &label)?,
            stage,
            sequence,
            status,
            entry_criteria_count: string_array_count(record, "entry_criteria", &label)?,
            exit_criteria_count: string_array_count(record, "exit_criteria", &label)?,
            required_evidence_count: string_array_count(record, "required_evidence_ids", &label)?,
            authority_count: string_array_count(record, "authority_record_ids", &label)?,
        });
    }
    Ok((rows, counts))
}

fn project_requirement_graph(
    program: &Map<String, Value>,
) -> Result<RequirementGraphProjection, String> {
    let label = "engineering_program.requirement_graph";
    let graph = required_object(program, "requirement_graph", "engineering_program")?;
    Ok(RequirementGraphProjection {
        id: required_id(graph, "id", label)?,
        requirement_count: string_array_count(graph, "requirement_ids", label)?,
        requirement_node_count: string_array_count(graph, "requirement_node_ids", label)?,
        dependency_link_count: string_array_count(graph, "dependency_link_ids", label)?,
    })
}

fn project_analysis_graph(program: &Map<String, Value>) -> Result<AnalysisGraphProjection, String> {
    let label = "engineering_program.analysis_graph";
    let graph = required_object(program, "analysis_graph", "engineering_program")?;
    Ok(AnalysisGraphProjection {
        id: required_id(graph, "id", label)?,
        task_count: string_array_count(graph, "task_ids", label)?,
        task_node_count: string_array_count(graph, "task_node_ids", label)?,
        claim_count: string_array_count(graph, "claim_ids", label)?,
        dependency_link_count: string_array_count(graph, "dependency_link_ids", label)?,
    })
}

fn project_product_definition_graph(
    program: &Map<String, Value>,
) -> Result<ProductDefinitionGraphProjection, String> {
    let label = "engineering_program.product_definition_graph";
    let graph = required_object(program, "product_definition_graph", "engineering_program")?;
    Ok(ProductDefinitionGraphProjection {
        id: required_id(graph, "id", label)?,
        node_count: string_array_count(graph, "node_ids", label)?,
        edge_count: string_array_count(graph, "edge_ids", label)?,
        interface_count: string_array_count(graph, "interface_ids", label)?,
        parameter_count: string_array_count(graph, "parameter_ids", label)?,
        artifact_count: string_array_count(graph, "artifact_ids", label)?,
        configuration_count: string_array_count(graph, "configuration_ids", label)?,
        dependency_link_count: string_array_count(graph, "dependency_link_ids", label)?,
    })
}

fn project_claim_evidence_graph(
    program: &Map<String, Value>,
) -> Result<ClaimEvidenceGraphProjection, String> {
    let label = "engineering_program.claim_evidence_graph";
    let graph = required_object(program, "claim_evidence_graph", "engineering_program")?;
    let claims = required_array(graph, "claims", label)?;
    let mut passed_claim_count = 0;
    let mut stale_claim_count = 0;
    let mut truth_state_counts = BTreeMap::new();
    for (index, value) in claims.iter().enumerate() {
        let item_label = format!("{label}.claims[{index}]");
        let claim = value_object(value, &item_label)?;
        required_id(claim, "id", &item_label)?;
        let status = required_id(claim, "status", &item_label)?;
        if status == "passed" {
            passed_claim_count += 1;
        }
        let stale = required_bool(claim, "stale", &item_label)?;
        if stale {
            stale_claim_count += 1;
        }
        let truth = required_id(claim, "truth_state", &item_label)?;
        if !ENGINEERING_TRUTH_STATES.contains(&truth.as_str()) {
            return Err(format!("{item_label}.truth_state is unsupported"));
        }
        *truth_state_counts.entry(truth).or_insert(0) += 1;
        string_array_count(claim, "evidence_binding_ids", &item_label)?;
        string_array_count(claim, "limitations", &item_label)?;
    }
    let bindings = required_array(graph, "evidence_bindings", label)?;
    let mut current_evidence_binding_count = 0;
    for (index, value) in bindings.iter().enumerate() {
        let item_label = format!("{label}.evidence_bindings[{index}]");
        let binding = value_object(value, &item_label)?;
        required_id(binding, "id", &item_label)?;
        let validity = required_id(binding, "validity", &item_label)?;
        if matches!(validity.as_str(), "current" | "carried_forward") {
            current_evidence_binding_count += 1;
        }
        required_id(binding, "evidence_id", &item_label)?;
        required_id(binding, "claim_id", &item_label)?;
        required_id(binding, "revision_id", &item_label)?;
    }
    Ok(ClaimEvidenceGraphProjection {
        id: required_id(graph, "id", label)?,
        claim_count: claims.len(),
        passed_claim_count,
        stale_claim_count,
        evidence_binding_count: bindings.len(),
        current_evidence_binding_count,
        dependency_link_count: string_array_count(graph, "dependency_link_ids", label)?,
        truth_state_counts,
    })
}

fn project_competency(program: &Map<String, Value>) -> Result<CompetencyProjection, String> {
    let label = "engineering_program.competency_graph";
    let graph = required_object(program, "competency_graph", "engineering_program")?;
    let assessments = required_array(graph, "assessments", label)?;
    let mut assessed_levels: BTreeMap<String, u64> = BTreeMap::new();
    for (index, value) in assessments.iter().enumerate() {
        let item_label = format!("{label}.assessments[{index}]");
        let assessment = value_object(value, &item_label)?;
        required_id(assessment, "id", &item_label)?;
        let competency_id = required_id(assessment, "competency_id", &item_label)?;
        let level = bounded_level(assessment, "level", 0, &item_label)?;
        let evidence_count = string_array_count(assessment, "evidence_ids", &item_label)?;
        let independent_count =
            string_array_count(assessment, "independent_evidence_ids", &item_label)?;
        if level >= 3 && (evidence_count == 0 || independent_count == 0) {
            return Err(format!(
                "{item_label} advanced level lacks independent evidence"
            ));
        }
        assessed_levels
            .entry(competency_id)
            .and_modify(|current| *current = (*current).max(level))
            .or_insert(level);
    }
    let values = required_array(graph, "requirements", label)?;
    let mut rows = Vec::new();
    let mut gap_total = 0u64;
    let mut unmet_requirement_count = 0;
    for (index, value) in values.iter().enumerate() {
        let item_label = format!("{label}.requirements[{index}]");
        let requirement = value_object(value, &item_label)?;
        let competency_id = required_id(requirement, "competency_id", &item_label)?;
        let required_level = bounded_level(requirement, "required_level", 1, &item_label)?;
        let gap = bounded_level(requirement, "gap", 0, &item_label)?;
        gap_total = gap_total.saturating_add(gap);
        if gap > 0 {
            unmet_requirement_count += 1;
        }
        let row = CompetencyRequirementProjection {
            id: required_id(requirement, "id", &item_label)?,
            task_id: required_id(requirement, "task_id", &item_label)?,
            program_declared_assessed_level: assessed_levels.get(&competency_id).copied(),
            competency_id,
            required_level,
            gap,
            rationale: required_text(requirement, "rationale", &item_label)?,
            risk_driver_count: string_array_count(requirement, "risk_drivers", &item_label)?,
            matched_signal_count: string_array_count(requirement, "matched_signals", &item_label)?,
        };
        if rows.len() < MAX_PROJECTED_PROGRAM_ROWS {
            rows.push(row);
        }
    }
    string_array_count(graph, "dependency_link_ids", label)?;
    Ok(CompetencyProjection {
        graph_id: required_id(graph, "id", label)?,
        taxonomy_id: required_id(graph, "taxonomy_id", label)?,
        taxonomy_version: required_id(graph, "taxonomy_version", label)?,
        requirements: rows,
        requirement_total: values.len(),
        assessment_total: assessments.len(),
        gap_total,
        unmet_requirement_count,
    })
}

fn project_capabilities(
    program: &Map<String, Value>,
) -> Result<CapabilityRegistryProjection, String> {
    let label = "engineering_program.capability_registry";
    let registry = required_object(program, "capability_registry", "engineering_program")?;
    let values = required_array(registry, "records", label)?;
    let mut rows = Vec::new();
    let mut available_count = 0;
    let mut acquisition_request_count = 0;
    let mut limitation_total = 0;
    for (index, value) in values.iter().enumerate() {
        let item_label = format!("{label}.records[{index}]");
        let record = value_object(value, &item_label)?;
        let availability = required_id(record, "availability", &item_label)?;
        if matches!(availability.as_str(), "available" | "installed") {
            available_count += 1;
        }
        let acquisition_label = format!("{item_label}.acquisition");
        let acquisition = required_object(record, "acquisition", &item_label)?;
        let acquisition_mode = required_id(acquisition, "mode", &acquisition_label)?;
        let acquisition_source = required_text(acquisition, "source", &acquisition_label)?;
        let acquired_at = required_text(acquisition, "acquired_at", &acquisition_label)?;
        let approval_required =
            required_bool(acquisition, "approval_required", &acquisition_label)?;
        required_text(acquisition, "license_or_terms", &acquisition_label)?;
        let acquisition_requested = approval_required
            || matches!(
                acquisition_mode.as_str(),
                "requested" | "pending" | "acquire" | "install"
            );
        if acquisition_requested {
            acquisition_request_count += 1;
        }
        let limitations = required_string_array(record, "limits", &item_label)?;
        limitation_total += limitations.len();
        let row = CapabilityProjection {
            id: required_id(record, "id", &item_label)?,
            capability_key: required_id(record, "capability_key", &item_label)?,
            version: required_id(record, "version", &item_label)?,
            availability,
            acquisition_mode,
            acquisition_source,
            acquired_at,
            approval_required,
            acquisition_requested,
            limitations: limitations
                .iter()
                .take(MAX_PROJECTED_LIMITATIONS)
                .cloned()
                .collect(),
            limitation_total: limitations.len(),
        };
        if rows.len() < MAX_PROJECTED_PROGRAM_ROWS {
            rows.push(row);
        }
    }
    Ok(CapabilityRegistryProjection {
        id: required_id(registry, "id", label)?,
        registry_version: required_id(registry, "registry_version", label)?,
        captured_at: required_text(registry, "captured_at", label)?,
        source_registry_hash: required_id(registry, "source_registry_hash", label)?,
        records: rows,
        record_total: values.len(),
        available_count,
        acquisition_request_count,
        limitation_total,
    })
}

fn project_notebook(
    program: &Map<String, Value>,
) -> Result<(Vec<NotebookActionProjection>, usize), String> {
    let label = "engineering_program.notebook";
    let notebook = required_object(program, "notebook", "engineering_program")?;
    required_id(notebook, "id", label)?;
    let values = required_array(notebook, "entries", label)?;
    let mut entries = Vec::with_capacity(values.len());
    let mut prior_sequence = 0;
    for (index, value) in values.iter().enumerate() {
        let item_label = format!("{label}.entries[{index}]");
        let entry = value_object(value, &item_label)?;
        let sequence = required_u64(entry, "sequence", &item_label)?;
        if sequence == 0 || sequence <= prior_sequence {
            return Err(format!("{item_label}.sequence is not strictly increasing"));
        }
        prior_sequence = sequence;
        entries.push(NotebookActionProjection {
            id: required_id(entry, "id", &item_label)?,
            sequence,
            created_at: required_text(entry, "created_at", &item_label)?,
            author: required_text(entry, "author", &item_label)?,
            entry_type: required_id(entry, "entry_type", &item_label)?,
            text: required_text(entry, "text", &item_label)?,
            limitation_count: string_array_count(entry, "limitations", &item_label)?,
        });
    }
    entries.reverse();
    entries.truncate(MAX_PROJECTED_PROGRAM_ROWS);
    Ok((entries, values.len()))
}

fn project_risks(program: &Map<String, Value>) -> Result<(Vec<RiskProjection>, usize), String> {
    let values = required_array(program, "risks", "engineering_program")?;
    let mut rows = Vec::new();
    for (index, value) in values.iter().enumerate() {
        let label = format!("engineering_program.risks[{index}]");
        let record = value_object(value, &label)?;
        required_text(record, "cause", &label)?;
        required_text(record, "consequence", &label)?;
        let row = RiskProjection {
            id: required_id(record, "id", &label)?,
            description: required_text(record, "description", &label)?,
            likelihood: required_id(record, "likelihood", &label)?,
            severity: required_id(record, "severity", &label)?,
            owner: required_text(record, "owner", &label)?,
            status: required_id(record, "status", &label)?,
            mitigation_count: string_array_count(record, "mitigation_ids", &label)?,
            dependency_count: string_array_count(record, "dependency_ids", &label)?,
        };
        if rows.len() < MAX_PROJECTED_PROGRAM_ROWS {
            rows.push(row);
        }
    }
    Ok((rows, values.len()))
}

fn project_configurations(
    program: &Map<String, Value>,
) -> Result<(Vec<ConfigurationProjection>, usize), String> {
    let values = required_array(program, "configurations", "engineering_program")?;
    let mut rows = Vec::new();
    for (index, value) in values.iter().enumerate() {
        let label = format!("engineering_program.configurations[{index}]");
        let record = value_object(value, &label)?;
        let row = ConfigurationProjection {
            id: required_id(record, "id", &label)?,
            name: required_text(record, "name", &label)?,
            baseline: required_id(record, "baseline", &label)?,
            status: required_id(record, "status", &label)?,
            parent_configuration_id: optional_id(record, "parent_configuration_id", &label)?,
            fingerprint: required_id(record, "fingerprint", &label)?,
            node_count: string_array_count(record, "node_ids", &label)?,
            parameter_count: string_array_count(record, "parameter_ids", &label)?,
        };
        if rows.len() < MAX_PROJECTED_PROGRAM_ROWS {
            rows.push(row);
        }
    }
    Ok((rows, values.len()))
}

fn project_authority(program: &Map<String, Value>) -> Result<BTreeSet<String>, String> {
    let values = required_array(program, "authority_records", "engineering_program")?;
    let mut authority = BTreeSet::new();
    for (index, value) in values.iter().enumerate() {
        let label = format!("engineering_program.authority_records[{index}]");
        let record = value_object(value, &label)?;
        let id = required_id(record, "id", &label)?;
        required_bool(record, "human", &label)?;
        required_id(record, "scope", &label)?;
        required_id(record, "decision", &label)?;
        required_text(record, "actor_id", &label)?;
        required_text(record, "actor_name", &label)?;
        required_text(record, "signed_at", &label)?;
        string_array_count(record, "evidence_ids", &label)?;
        string_array_count(record, "limitations", &label)?;
        if !authority.insert(id) {
            return Err("engineering_program authority record IDs are not unique".into());
        }
    }
    Ok(authority)
}

fn project_releases(
    program: &Map<String, Value>,
    authority: &BTreeSet<String>,
) -> Result<(Vec<ReleaseBoundaryProjection>, usize), String> {
    let values = required_array(program, "release_boundaries", "engineering_program")?;
    let mut rows = Vec::new();
    for (index, value) in values.iter().enumerate() {
        let label = format!("engineering_program.release_boundaries[{index}]");
        let record = value_object(value, &label)?;
        let kind = required_id(record, "kind", &label)?;
        let authority_ids = required_string_array(record, "authority_record_ids", &label)?;
        if authority_ids.iter().any(|id| !authority.contains(id)) {
            return Err(format!(
                "{label}.authority_record_ids contains an unknown authority"
            ));
        }
        let row = ReleaseBoundaryProjection {
            id: required_id(record, "id", &label)?,
            kind,
            program_declared_status: required_id(record, "status", &label)?,
            configuration_count: string_array_count(record, "configuration_ids", &label)?,
            mandatory_requirement_count: string_array_count(
                record,
                "mandatory_requirement_ids",
                &label,
            )?,
            claim_count: string_array_count(record, "claim_ids", &label)?,
            authority_count: authority_ids.len(),
        };
        string_array_count(record, "limitations", &label)?;
        if rows.len() < MAX_PROJECTED_PROGRAM_ROWS {
            rows.push(row);
        }
    }
    Ok((rows, values.len()))
}

fn project_invalidations(
    program: &Map<String, Value>,
) -> Result<(Vec<ProgramInvalidationProjection>, usize), String> {
    let values = required_array(program, "invalidations", "engineering_program")?;
    let mut rows = Vec::with_capacity(values.len().min(MAX_PROJECTED_PROGRAM_ROWS));
    for (index, value) in values.iter().enumerate() {
        let label = format!("engineering_program.invalidations[{index}]");
        let record = value_object(value, &label)?;
        let row = ProgramInvalidationProjection {
            id: required_id(record, "id", &label)?,
            reason: required_text(record, "reason", &label)?,
            prior_revision_id: required_id(record, "prior_revision_id", &label)?,
            new_revision_id: required_id(record, "new_revision_id", &label)?,
            created_at: required_text(record, "created_at", &label)?,
            changed_count: string_array_count(record, "changed_ids", &label)?,
            stale_descendant_count: string_array_count(record, "stale_descendant_ids", &label)?,
            carried_evidence_count: string_array_count(
                record,
                "carried_forward_evidence_binding_ids",
                &label,
            )?,
        };
        if values.len() - index <= MAX_PROJECTED_PROGRAM_ROWS {
            rows.push(row);
        }
    }
    Ok((rows, values.len()))
}

fn project_verified_release_authority(
    value: &Value,
) -> Result<VerifiedReleaseAuthorityProjection, String> {
    let label = "release_authority";
    let root = value_object(value, label)?;
    require_exact_keys(
        root,
        &[
            "baseline",
            "decision_status",
            "authority_status",
            "authorization",
            "projection",
            "authorization_origin",
            "withdrawal_origin",
        ],
        label,
    )?;
    let _ = required_object(root, "decision_status", label)?;
    let baseline_value = required_object(root, "baseline", label)?;
    require_exact_keys(
        baseline_value,
        &[
            "project_id",
            "state_id",
            "generation",
            "revision_id",
            "state_hash",
            "reviewed_generation_state_hash",
        ],
        "release_authority.baseline",
    )?;
    let baseline = ReleaseBaselineProjection {
        project_id: required_id(baseline_value, "project_id", "release_authority.baseline")?,
        state_id: required_id(baseline_value, "state_id", "release_authority.baseline")?,
        generation: required_id(baseline_value, "generation", "release_authority.baseline")?,
        revision_id: required_id(baseline_value, "revision_id", "release_authority.baseline")?,
        state_hash: required_digest(baseline_value, "state_hash", "release_authority.baseline")?,
        reviewed_generation_state_hash: required_digest(
            baseline_value,
            "reviewed_generation_state_hash",
            "release_authority.baseline",
        )?,
    };
    let authority_status = match required_id(root, "authority_status", label)?.as_str() {
        "reviewing" => ReleaseAuthorityStatus::Reviewing,
        "authorized" => ReleaseAuthorityStatus::Authorized,
        "withdrawn" => ReleaseAuthorityStatus::Withdrawn,
        _ => return Err("release_authority.authority_status is unsupported".into()),
    };
    let projection = required_object(root, "projection", label)?;
    require_exact_keys(
        projection,
        &[
            "status",
            "authorization_id",
            "authorization_hash",
            "authorization_generation",
            "withdrawal_id",
            "withdrawal_hash",
            "withdrawal_generation",
            "in_sync",
        ],
        "release_authority.projection",
    )?;
    let audit = ReleaseAuditProjection {
        authorization_id: required_optional_id(
            projection,
            "authorization_id",
            "release_authority.projection",
        )?,
        authorization_hash: required_optional_digest(
            projection,
            "authorization_hash",
            "release_authority.projection",
        )?,
        authorization_generation: required_optional_id(
            projection,
            "authorization_generation",
            "release_authority.projection",
        )?,
        withdrawal_id: required_optional_id(
            projection,
            "withdrawal_id",
            "release_authority.projection",
        )?,
        withdrawal_hash: required_optional_digest(
            projection,
            "withdrawal_hash",
            "release_authority.projection",
        )?,
        withdrawal_generation: required_optional_id(
            projection,
            "withdrawal_generation",
            "release_authority.projection",
        )?,
        authorization_origin: project_audit_origin(
            root.get("authorization_origin"),
            "release_authority.authorization_origin",
        )?,
        withdrawal_origin: project_audit_origin(
            root.get("withdrawal_origin"),
            "release_authority.withdrawal_origin",
        )?,
    };
    if required_id(projection, "status", "release_authority.projection")?
        != match authority_status {
            ReleaseAuthorityStatus::Reviewing => "reviewing",
            ReleaseAuthorityStatus::Authorized => "authorized",
            ReleaseAuthorityStatus::Withdrawn => "withdrawn",
        }
        || !required_bool(projection, "in_sync", "release_authority.projection")?
    {
        return Err("release_authority projection is not an in-sync authority result".into());
    }
    let authorization = match root.get("authorization") {
        Some(Value::Null) => None,
        Some(value) => Some(project_release_authorization(value, &baseline)?),
        None => return Err("release_authority.authorization is missing".into()),
    };
    match authority_status {
        ReleaseAuthorityStatus::Reviewing => {
            if authorization.is_some()
                || audit.authorization_id.is_some()
                || audit.authorization_hash.is_some()
                || audit.authorization_generation.is_some()
                || audit.withdrawal_id.is_some()
                || audit.withdrawal_hash.is_some()
                || audit.withdrawal_generation.is_some()
                || audit.authorization_origin.is_some()
                || audit.withdrawal_origin.is_some()
            {
                return Err("reviewing release authority must not contain provenance".into());
            }
        }
        ReleaseAuthorityStatus::Authorized => {
            let authorization = authorization
                .as_ref()
                .ok_or_else(|| "authorized release authority lacks a receipt".to_owned())?;
            if audit.authorization_id.as_deref() != Some(&authorization.id)
                || audit.authorization_hash.as_deref() != Some(&authorization.authorization_hash)
                || audit.authorization_generation.is_none()
                || audit
                    .authorization_origin
                    .as_ref()
                    .map(|origin| &origin.generation)
                    != audit.authorization_generation.as_ref()
                || audit.withdrawal_id.is_some()
                || audit.withdrawal_hash.is_some()
                || audit.withdrawal_generation.is_some()
                || audit.withdrawal_origin.is_some()
            {
                return Err("authorized release authority has inconsistent provenance".into());
            }
        }
        ReleaseAuthorityStatus::Withdrawn => {
            if authorization.is_some()
                || audit.authorization_id.is_none()
                || audit.authorization_hash.is_none()
                || audit.authorization_generation.is_none()
                || audit.withdrawal_id.is_none()
                || audit.withdrawal_hash.is_none()
                || audit.withdrawal_generation.is_none()
                || audit
                    .authorization_origin
                    .as_ref()
                    .map(|origin| &origin.generation)
                    != audit.authorization_generation.as_ref()
                || audit
                    .withdrawal_origin
                    .as_ref()
                    .map(|origin| &origin.generation)
                    != audit.withdrawal_generation.as_ref()
            {
                return Err("withdrawn release authority has inconsistent provenance".into());
            }
        }
    }
    Ok(VerifiedReleaseAuthorityProjection {
        baseline,
        authority_status,
        authorization,
        audit,
    })
}

fn project_verified_competency_authority(
    value: &Value,
) -> Result<VerifiedCompetencyAuthorityProjection, String> {
    let root = value_object(value, "competency_authority")?;
    require_exact_keys(
        root,
        &[
            "projection_version",
            "run_id",
            "baseline",
            "requested_subject_id",
            "available_subject_ids",
            "subjects_truncated",
            "subjects",
        ],
        "competency_authority",
    )?;
    if root.get("projection_version").and_then(Value::as_u64) != Some(1)
        || !root.get("requested_subject_id").is_some_and(Value::is_null)
    {
        return Err("competency authority root is incompatible".into());
    }
    let baseline_value = required_object(root, "baseline", "competency_authority")?;
    require_exact_keys(
        baseline_value,
        &[
            "project_id",
            "state_id",
            "generation",
            "revision_id",
            "state_hash",
            "reviewed_generation_state_hash",
        ],
        "competency_authority.baseline",
    )?;
    let baseline = ReleaseBaselineProjection {
        project_id: required_id(
            baseline_value,
            "project_id",
            "competency_authority.baseline",
        )?,
        state_id: required_id(baseline_value, "state_id", "competency_authority.baseline")?,
        generation: required_id(
            baseline_value,
            "generation",
            "competency_authority.baseline",
        )?,
        revision_id: required_id(
            baseline_value,
            "revision_id",
            "competency_authority.baseline",
        )?,
        state_hash: required_digest(
            baseline_value,
            "state_hash",
            "competency_authority.baseline",
        )?,
        reviewed_generation_state_hash: required_digest(
            baseline_value,
            "reviewed_generation_state_hash",
            "competency_authority.baseline",
        )?,
    };
    let available = required_array(root, "available_subject_ids", "competency_authority")?;
    let subjects = required_array(root, "subjects", "competency_authority")?;
    if available.len() != subjects.len() {
        return Err("competency authority subjects do not match availability".into());
    }
    let mut result = Vec::with_capacity(subjects.len());
    for (index, value) in subjects.iter().enumerate() {
        result.push(project_competency_subject(value, &baseline, index)?);
    }
    let ids: Vec<String> = result
        .iter()
        .map(|subject| subject.subject_id.clone())
        .collect();
    let available_ids: Vec<String> = available
        .iter()
        .map(|value| {
            value
                .as_str()
                .map(ToOwned::to_owned)
                .ok_or_else(|| "competency availability must contain identities".to_owned())
        })
        .collect::<Result<_, _>>()?;
    if ids != available_ids || ids.windows(2).any(|pair| pair[0] >= pair[1]) {
        return Err("competency authority subjects are not canonical".into());
    }
    Ok(VerifiedCompetencyAuthorityProjection {
        run_id: required_id(root, "run_id", "competency_authority")?,
        baseline,
        subjects_truncated: required_bool(root, "subjects_truncated", "competency_authority")?,
        subjects: result,
    })
}

fn project_competency_subject(
    value: &Value,
    baseline: &ReleaseBaselineProjection,
    index: usize,
) -> Result<VerifiedCompetencySubjectProjection, String> {
    let label = format!("competency_authority.subjects[{index}]");
    let subject = value_object(value, &label)?;
    require_exact_keys(
        subject,
        &["subject_id", "advisory", "verified", "projection"],
        &label,
    )?;
    let subject_id = required_id(subject, "subject_id", &label)?;
    let advisory = required_object(subject, "advisory", &label)?;
    require_exact_keys(
        advisory,
        &["assessment_levels", "gap_count", "authority"],
        &format!("{label}.advisory"),
    )?;
    if required_id(advisory, "authority", &label)? != "advisory_engineering_program" {
        return Err("competency advisory authority is incompatible".into());
    }
    let verified = required_object(subject, "verified", &label)?;
    require_exact_keys(
        verified,
        &[
            "levels",
            "gap_count",
            "active_awards",
            "award_history",
            "authority",
            "trust_policy_hash",
        ],
        &format!("{label}.verified"),
    )?;
    if required_id(verified, "authority", &label)? != "CompetencyAwardService" {
        return Err("competency verified authority is incompatible".into());
    }
    let history_values = required_array(verified, "award_history", &label)?;
    let mut history = Vec::with_capacity(history_values.len());
    for record in history_values {
        history.push(project_competency_history(
            record,
            baseline,
            &subject_id,
            &label,
        )?);
    }
    let active_values = required_array(verified, "active_awards", &label)?;
    let mut active = Vec::with_capacity(active_values.len());
    for record in active_values {
        let record = value_object(record, &label)?;
        require_exact_keys(record, &["award", "immutable_origin"], &label)?;
        active.push(project_competency_award(
            required_object(record, "award", &label)?,
            required_object(record, "immutable_origin", &label)?,
            baseline,
            &subject_id,
            &label,
        )?);
    }
    let projection = required_object(subject, "projection", &label)?;
    require_exact_keys(
        projection,
        &[
            "subject_id",
            "advisory_gap_count",
            "verified_gap_count",
            "authority_generation",
            "authority_state_hash",
            "in_sync",
        ],
        &format!("{label}.projection"),
    )?;
    if required_optional_id(projection, "subject_id", &label)?.as_deref() != Some(&subject_id) {
        return Err("competency projection subject is inconsistent".into());
    }
    // This run-local cache tracks one subject; discovery may correctly expose
    // additional verified subjects with `in_sync=false`. Audit authority stays valid.
    let _cache_in_sync = required_bool(projection, "in_sync", &label)?;
    Ok(VerifiedCompetencySubjectProjection {
        subject_id,
        verified_gap_count: projection
            .get("verified_gap_count")
            .and_then(Value::as_u64)
            .ok_or_else(|| "competency verified gap is invalid".to_owned())?,
        authority_generation: required_optional_id(projection, "authority_generation", &label)?,
        authority_state_hash: required_optional_digest(projection, "authority_state_hash", &label)?,
        active_awards: active,
        award_history: history,
        trust_policy_hash: required_digest(verified, "trust_policy_hash", &label)?,
    })
}

fn project_competency_history(
    value: &Value,
    baseline: &ReleaseBaselineProjection,
    subject_id: &str,
    label: &str,
) -> Result<CompetencyAwardHistoryProjection, String> {
    let record = value_object(value, label)?;
    require_exact_keys(
        record,
        &[
            "award",
            "award_origin",
            "withdrawal",
            "withdrawal_origin",
            "active",
        ],
        label,
    )?;
    let award = project_competency_award(
        required_object(record, "award", label)?,
        required_object(record, "award_origin", label)?,
        baseline,
        subject_id,
        label,
    )?;
    let active = required_bool(record, "active", label)?;
    let withdrawal = match record.get("withdrawal") {
        Some(Value::Null) => None,
        Some(value) => {
            let withdrawal = value_object(value, label)?;
            let origin = project_competency_origin(
                required_object(record, "withdrawal_origin", label)?,
                &required_id(withdrawal, "id", label)?,
                label,
            )?;
            Some(CompetencyWithdrawalProjection {
                id: required_id(withdrawal, "id", label)?,
                award_id: required_id(withdrawal, "award_id", label)?,
                withdrawal_hash: required_digest(withdrawal, "withdrawal_hash", label)?,
                origin,
            })
        }
        _ => return Err("competency withdrawal missing".into()),
    };
    if active != withdrawal.is_none()
        || withdrawal
            .as_ref()
            .is_some_and(|withdrawal| withdrawal.award_id != award.id)
    {
        return Err("competency history is inconsistent".into());
    }
    Ok(CompetencyAwardHistoryProjection { award, withdrawal })
}
fn project_competency_award(
    award: &Map<String, Value>,
    origin: &Map<String, Value>,
    baseline: &ReleaseBaselineProjection,
    subject_id: &str,
    label: &str,
) -> Result<CompetencyAwardProjection, String> {
    let id = required_id(award, "id", label)?;
    let origin = project_competency_origin(origin, &id, label)?;
    let result = CompetencyAwardProjection {
        id,
        subject_id: required_id(award, "subject_id", label)?,
        competency_id: required_id(award, "competency_id", label)?,
        level: award
            .get("level")
            .and_then(Value::as_u64)
            .filter(|level| (3..=4).contains(level))
            .ok_or_else(|| "competency award level is invalid".to_owned())?,
        award_hash: required_digest(award, "award_hash", label)?,
        origin,
    };
    if result.subject_id != subject_id
        || required_id(award, "project_id", label)? != baseline.project_id
        || required_id(award, "revision_id", label)? != baseline.revision_id
        || required_id(award, "reviewed_generation_id", label)? != baseline.generation
        || required_digest(award, "reviewed_generation_state_hash", label)?
            != baseline.reviewed_generation_state_hash
        || required_id(award, "verified_state_id", label)? != baseline.state_id
        || required_digest(award, "verified_state_hash", label)? != baseline.state_hash
    {
        return Err("competency award does not bind authority baseline".into());
    }
    Ok(result)
}
fn project_competency_origin(
    origin: &Map<String, Value>,
    expected_id: &str,
    label: &str,
) -> Result<ReleaseAuditOriginProjection, String> {
    require_exact_keys(
        origin,
        &[
            "generation",
            "parent_generation",
            "state_hash",
            "changed_entity_ids",
            "created_at",
        ],
        label,
    )?;
    let changed = required_array(origin, "changed_entity_ids", label)?;
    if changed.len() != 1 || changed[0].as_str() != Some(expected_id) {
        return Err("competency origin does not bind its record".into());
    }
    Ok(ReleaseAuditOriginProjection {
        generation: required_id(origin, "generation", label)?,
        parent_generation: required_optional_id(origin, "parent_generation", label)?,
        state_hash: required_digest(origin, "state_hash", label)?,
        created_at: required_release_timestamp(origin, "created_at", label)?,
    })
}

fn project_audit_origin(
    value: Option<&Value>,
    label: &str,
) -> Result<Option<ReleaseAuditOriginProjection>, String> {
    let value = value.ok_or_else(|| format!("{label} is missing"))?;
    if value.is_null() {
        return Ok(None);
    }
    let record = value_object(value, label)?;
    require_exact_keys(
        record,
        &[
            "generation",
            "parent_generation",
            "state_hash",
            "created_at",
        ],
        label,
    )?;
    Ok(Some(ReleaseAuditOriginProjection {
        generation: required_id(record, "generation", label)?,
        parent_generation: required_optional_id(record, "parent_generation", label)?,
        state_hash: required_digest(record, "state_hash", label)?,
        created_at: required_release_timestamp(record, "created_at", label)?,
    }))
}

fn project_release_authorization(
    value: &Value,
    baseline: &ReleaseBaselineProjection,
) -> Result<ReleaseAuthorizationProjection, String> {
    let label = "release_authority.authorization";
    let record = value_object(value, label)?;
    let authorization = ReleaseAuthorizationProjection {
        id: required_id(record, "id", label)?,
        authorization_hash: required_digest(record, "authorization_hash", label)?,
        project_id: required_id(record, "project_id", label)?,
        revision_id: required_id(record, "revision_id", label)?,
        reviewed_generation_id: required_id(record, "reviewed_generation_id", label)?,
        reviewed_generation_state_hash: required_digest(
            record,
            "reviewed_generation_state_hash",
            label,
        )?,
        verified_state_id: required_id(record, "verified_state_id", label)?,
        verified_state_hash: required_digest(record, "verified_state_hash", label)?,
    };
    if authorization.project_id != baseline.project_id
        || authorization.revision_id != baseline.revision_id
        || authorization.reviewed_generation_id != baseline.generation
        || authorization.verified_state_id != baseline.state_id
        || authorization.verified_state_hash != baseline.state_hash
        || authorization.reviewed_generation_state_hash != baseline.reviewed_generation_state_hash
    {
        return Err("release authorization does not bind the returned baseline".into());
    }
    Ok(authorization)
}

fn require_exact_keys(
    object: &Map<String, Value>,
    expected: &[&str],
    label: &str,
) -> Result<(), String> {
    let expected: BTreeSet<&str> = expected.iter().copied().collect();
    if object.len() != expected.len() || object.keys().any(|key| !expected.contains(key.as_str())) {
        return Err(format!("{label} has an incompatible field set"));
    }
    Ok(())
}

fn required_optional_id(
    object: &Map<String, Value>,
    key: &str,
    label: &str,
) -> Result<Option<String>, String> {
    if !object.contains_key(key) {
        return Err(format!("{label}.{key} is missing"));
    }
    optional_id(object, key, label)
}

fn required_digest(object: &Map<String, Value>, key: &str, label: &str) -> Result<String, String> {
    let value = required_string(object, key, label, 72, true)?;
    normalize_digest(&value).ok_or_else(|| format!("{label}.{key} must be a SHA-256 digest"))
}

fn required_optional_digest(
    object: &Map<String, Value>,
    key: &str,
    label: &str,
) -> Result<Option<String>, String> {
    let Some(value) = object.get(key) else {
        return Err(format!("{label}.{key} is missing"));
    };
    if value.is_null() {
        return Ok(None);
    }
    let value = value
        .as_str()
        .ok_or_else(|| format!("{label}.{key} must be a digest or null"))?;
    normalize_digest(value)
        .map(Some)
        .ok_or_else(|| format!("{label}.{key} must be a SHA-256 digest or null"))
}

fn normalize_digest(value: &str) -> Option<String> {
    let value = value.strip_prefix("sha256:").unwrap_or(value);
    (value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit()))
        .then(|| value.to_ascii_lowercase())
}

fn validate_pinned_run_id(
    run: &RunRecord,
    key: &str,
    expected: &str,
    label: &str,
) -> Result<(), String> {
    let Some(value) = run.extra.get(key) else {
        return Ok(());
    };
    let value = value
        .as_str()
        .ok_or_else(|| format!("run.{key} must be a string when present"))?;
    validate_string(
        value,
        &format!("run.{key}"),
        MAX_ENGINEERING_PROGRAM_ID_CHARS,
        true,
    )?;
    if value != expected {
        return Err(format!("run.{key} does not match {label}"));
    }
    Ok(())
}

fn validate_pinned_run_digest(
    run: &RunRecord,
    key: &str,
    expected: &str,
    label: &str,
) -> Result<(), String> {
    let Some(value) = run.extra.get(key) else {
        return Ok(());
    };
    let value = value
        .as_str()
        .ok_or_else(|| format!("run.{key} must be a SHA-256 digest when present"))?;
    if normalize_digest(value).as_deref() != Some(expected) {
        return Err(format!("run.{key} does not match {label}"));
    }
    Ok(())
}

fn required_release_timestamp(
    object: &Map<String, Value>,
    key: &str,
    label: &str,
) -> Result<String, String> {
    let timestamp = required_string(object, key, label, 32, true)?;
    canonical_rfc3339_timestamp(&timestamp)
        .then_some(timestamp)
        .ok_or_else(|| format!("{label}.{key} must be a canonical RFC3339 UTC timestamp"))
}

fn canonical_rfc3339_timestamp(value: &str) -> bool {
    let bytes = value.as_bytes();
    if !(20..=32).contains(&bytes.len())
        || !value.is_ascii()
        || bytes[4] != b'-'
        || bytes[7] != b'-'
        || bytes[10] != b'T'
        || bytes[13] != b':'
        || bytes[16] != b':'
        || !(bytes.ends_with(b"Z")
            || (bytes.len() >= 25
                && bytes[bytes.len() - 6] == b'+'
                && bytes[bytes.len() - 3] == b':'))
    {
        return false;
    }
    let digits = |start: usize, end: usize| bytes[start..end].iter().all(u8::is_ascii_digit);
    if !digits(0, 4)
        || !digits(5, 7)
        || !digits(8, 10)
        || !digits(11, 13)
        || !digits(14, 16)
        || !digits(17, 19)
    {
        return false;
    }
    let timezone_start = if bytes.ends_with(b"Z") {
        bytes.len() - 1
    } else {
        bytes.len() - 6
    };
    if timezone_start > 19
        && (bytes[19] != b'.' || timezone_start < 21 || !digits(20, timezone_start))
    {
        return false;
    }
    let number = |start: usize, end: usize| -> u32 {
        std::str::from_utf8(&bytes[start..end])
            .ok()
            .and_then(|part| part.parse().ok())
            .unwrap_or(u32::MAX)
    };
    let year = number(0, 4);
    let month = number(5, 7);
    let day = number(8, 10);
    let hour = number(11, 13);
    let minute = number(14, 16);
    let second = number(17, 19);
    if year == 0 || !(1..=12).contains(&month) || hour > 23 || minute > 59 || second > 59 {
        return false;
    }
    let leap_year = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days_in_month = match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if leap_year => 29,
        2 => 28,
        _ => return false,
    };
    if !(1..=days_in_month).contains(&day) {
        return false;
    }
    if timezone_start + 1 < bytes.len() {
        let offset_hour = number(timezone_start + 1, timezone_start + 3);
        let offset_minute = number(timezone_start + 4, timezone_start + 6);
        return offset_hour <= 23 && offset_minute <= 59;
    }
    true
}

fn required_object<'a>(
    object: &'a Map<String, Value>,
    key: &str,
    label: &str,
) -> Result<&'a Map<String, Value>, String> {
    let value = object
        .get(key)
        .ok_or_else(|| format!("{label}.{key} is missing"))?;
    value_object(value, &format!("{label}.{key}"))
}

fn value_object<'a>(value: &'a Value, label: &str) -> Result<&'a Map<String, Value>, String> {
    value
        .as_object()
        .ok_or_else(|| format!("{label} must be an object"))
}

fn required_array<'a>(
    object: &'a Map<String, Value>,
    key: &str,
    label: &str,
) -> Result<&'a Vec<Value>, String> {
    let values = object
        .get(key)
        .and_then(Value::as_array)
        .ok_or_else(|| format!("{label}.{key} must be an array"))?;
    if values.len() > MAX_ENGINEERING_PROGRAM_RECORDS {
        return Err(format!("{label}.{key} exceeds its native record bound"));
    }
    Ok(values)
}

fn required_id(object: &Map<String, Value>, key: &str, label: &str) -> Result<String, String> {
    required_string(object, key, label, MAX_ENGINEERING_PROGRAM_ID_CHARS, true)
}

fn optional_id(
    object: &Map<String, Value>,
    key: &str,
    label: &str,
) -> Result<Option<String>, String> {
    let Some(value) = object.get(key) else {
        return Ok(None);
    };
    if value.is_null() {
        return Ok(None);
    }
    let value = value
        .as_str()
        .ok_or_else(|| format!("{label}.{key} must be a string or null"))?;
    validate_string(
        value,
        &format!("{label}.{key}"),
        MAX_ENGINEERING_PROGRAM_ID_CHARS,
        true,
    )?;
    Ok(Some(value.to_owned()))
}

fn required_text(object: &Map<String, Value>, key: &str, label: &str) -> Result<String, String> {
    required_string(
        object,
        key,
        label,
        MAX_ENGINEERING_PROGRAM_STRING_CHARS,
        false,
    )
}

fn required_string(
    object: &Map<String, Value>,
    key: &str,
    label: &str,
    maximum_chars: usize,
    non_empty: bool,
) -> Result<String, String> {
    let value = object
        .get(key)
        .and_then(Value::as_str)
        .ok_or_else(|| format!("{label}.{key} must be a string"))?;
    validate_string(value, &format!("{label}.{key}"), maximum_chars, non_empty)?;
    Ok(value.to_owned())
}

fn validate_string(
    value: &str,
    label: &str,
    maximum_chars: usize,
    non_empty: bool,
) -> Result<(), String> {
    if (non_empty && value.is_empty()) || value.chars().count() > maximum_chars {
        return Err(format!("{label} is empty or exceeds its native bound"));
    }
    Ok(())
}

fn required_string_array(
    object: &Map<String, Value>,
    key: &str,
    label: &str,
) -> Result<Vec<String>, String> {
    let values = required_array(object, key, label)?;
    values
        .iter()
        .enumerate()
        .map(|(index, value)| {
            let value = value
                .as_str()
                .ok_or_else(|| format!("{label}.{key}[{index}] must be a string"))?;
            validate_string(
                value,
                &format!("{label}.{key}[{index}]"),
                MAX_ENGINEERING_PROGRAM_STRING_CHARS,
                false,
            )?;
            Ok(value.to_owned())
        })
        .collect()
}

fn string_array_count(
    object: &Map<String, Value>,
    key: &str,
    label: &str,
) -> Result<usize, String> {
    Ok(required_string_array(object, key, label)?.len())
}

fn required_u64(object: &Map<String, Value>, key: &str, label: &str) -> Result<u64, String> {
    object
        .get(key)
        .and_then(Value::as_u64)
        .ok_or_else(|| format!("{label}.{key} must be an unsigned integer"))
}

fn bounded_level(
    object: &Map<String, Value>,
    key: &str,
    minimum: u64,
    label: &str,
) -> Result<u64, String> {
    let value = required_u64(object, key, label)?;
    if !(minimum..=4).contains(&value) {
        return Err(format!("{label}.{key} is outside 0...4"));
    }
    Ok(value)
}

fn required_bool(object: &Map<String, Value>, key: &str, label: &str) -> Result<bool, String> {
    object
        .get(key)
        .and_then(Value::as_bool)
        .ok_or_else(|| format!("{label}.{key} must be a boolean"))
}

/// An inline artifact submitted with a brief.
///
/// Bytes are base64-encoded only at the HTTP boundary. The public model keeps
/// the exact local bytes and never invents a digest the server did not return.
#[derive(Clone, Debug, PartialEq)]
pub struct InputArtifact {
    pub filename: String,
    pub kind: String,
    pub bytes: Vec<u8>,
    pub provenance: Map<String, Value>,
}

impl InputArtifact {
    pub fn new(
        filename: impl Into<String>,
        kind: impl Into<String>,
        bytes: impl Into<Vec<u8>>,
    ) -> Self {
        Self {
            filename: filename.into(),
            kind: kind.into(),
            bytes: bytes.into(),
            provenance: Map::new(),
        }
    }
}

/// The only product families that may be selected as deterministic templates.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TemplateFamily {
    ElectronicsEnclosure,
    AdapterPlate,
}

impl TemplateFamily {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::ElectronicsEnclosure => "electronics_enclosure",
            Self::AdapterPlate => "adapter_plate",
        }
    }
}

/// A forward-compatible server status.
///
/// Lattice currently emits `running`, `recovering`, `finished`, and `error`,
/// but this newtype deliberately preserves future values instead of rejecting
/// the entire response.
#[derive(Clone, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct RunStatus(String);

impl RunStatus {
    pub fn new(value: impl Into<String>) -> Self {
        Self(value.into())
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }

    pub fn is_finished(&self) -> bool {
        self.0 == "finished"
    }

    pub fn is_error(&self) -> bool {
        self.0 == "error"
    }

    pub fn is_terminal(&self) -> bool {
        self.is_finished() || self.is_error()
    }
}

impl From<&str> for RunStatus {
    fn from(value: &str) -> Self {
        Self::new(value)
    }
}

impl AsRef<str> for RunStatus {
    fn as_ref(&self) -> &str {
        self.as_str()
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HealthResponse {
    pub status: String,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RunSummary {
    pub id: String,
    pub example: String,
    pub status: RunStatus,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ListRunsResponse {
    pub runs: Vec<RunSummary>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RunSubmission {
    pub run_id: String,
    #[serde(default)]
    pub parent: Option<String>,
    #[serde(default)]
    pub parent_generation: Option<String>,
    #[serde(default)]
    pub history_branch: Option<String>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

/// Fields projected by `GET /runs/{id}/status`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RunStatusResponse {
    pub id: String,
    pub status: RunStatus,
    #[serde(default)]
    pub state: Option<String>,
    #[serde(default)]
    pub passed: Option<bool>,
    #[serde(default)]
    pub error: Option<Value>,
    #[serde(default)]
    pub recovery_reason: Option<String>,
    #[serde(default)]
    pub parent: Option<String>,
    #[serde(default)]
    pub parent_generation: Option<String>,
    #[serde(default)]
    pub generation: Option<String>,
    #[serde(default)]
    pub checkpoint_generation: Option<String>,
    #[serde(default)]
    pub checkpoint_phase: Option<String>,
    #[serde(default)]
    pub completed_part_specs: Option<Vec<String>>,
    #[serde(default)]
    pub recovery_generation: Option<String>,
    #[serde(default)]
    pub resume_count: Option<u64>,
    #[serde(default)]
    pub resumed_from_generation: Option<String>,
    #[serde(default)]
    pub tier: Option<String>,
    #[serde(default)]
    pub assumptions: Option<Vec<Value>>,
    #[serde(default)]
    pub partial: Option<bool>,
    #[serde(default)]
    pub parts: Option<Value>,
    #[serde(default)]
    pub refusal: Option<Value>,
    #[serde(default)]
    pub history_status: Option<String>,
    #[serde(default)]
    pub history_project: Option<String>,
    #[serde(default)]
    pub history_branch: Option<String>,
    #[serde(default)]
    pub history_commit: Option<String>,
    #[serde(default)]
    pub history_object_format: Option<String>,
    #[serde(default)]
    pub history_authored_state_sha256: Option<String>,
    #[serde(default)]
    pub history_requires_regeneration: Option<bool>,
    #[serde(default)]
    pub history_error_code: Option<String>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

/// The full durable run record returned by `GET /runs/{id}`.
///
/// Named fields cover the native UI contract. `extra` keeps newer server
/// projections (for example invalidation or recovery metadata) intact.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RunRecord {
    pub id: String,
    pub status: RunStatus,
    #[serde(default)]
    pub example: Option<String>,
    #[serde(default)]
    pub product_family: Option<String>,
    #[serde(default)]
    pub intake_kind: Option<String>,
    #[serde(default)]
    pub state: Option<String>,
    #[serde(default)]
    pub passed: Option<bool>,
    #[serde(default)]
    pub error: Option<Value>,
    #[serde(default)]
    pub recovery_reason: Option<String>,
    #[serde(default)]
    pub previous_status: Option<RunStatus>,
    #[serde(default)]
    pub parent: Option<String>,
    #[serde(default)]
    pub parent_generation: Option<String>,
    #[serde(default)]
    pub generation: Option<String>,
    #[serde(default)]
    pub checkpoint_generation: Option<String>,
    #[serde(default)]
    pub checkpoint_phase: Option<String>,
    #[serde(default)]
    pub completed_part_specs: Option<Vec<String>>,
    #[serde(default)]
    pub recovery_generation: Option<String>,
    #[serde(default)]
    pub resume_count: Option<u64>,
    #[serde(default)]
    pub resumed_from_generation: Option<String>,
    #[serde(default)]
    pub tier: Option<String>,
    #[serde(default)]
    pub assumptions: Option<Vec<Value>>,
    #[serde(default)]
    pub partial: Option<bool>,
    #[serde(default)]
    pub parts: Option<Value>,
    #[serde(default)]
    pub refusal: Option<Value>,
    #[serde(default)]
    pub history_status: Option<String>,
    #[serde(default)]
    pub history_project: Option<String>,
    #[serde(default)]
    pub history_branch: Option<String>,
    #[serde(default)]
    pub history_commit: Option<String>,
    #[serde(default)]
    pub history_object_format: Option<String>,
    #[serde(default)]
    pub history_authored_state_sha256: Option<String>,
    #[serde(default)]
    pub history_requires_regeneration: Option<bool>,
    #[serde(default)]
    pub history_error_code: Option<String>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ArtifactList {
    pub generation: String,
    pub artifacts: Vec<String>,
    #[serde(default)]
    pub immutable_assets: Vec<ImmutableAssetDescriptor>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

/// One verified artifact identity advertised by the immutable download API.
///
/// The URL is retained for display and auditing. Downloads reconstruct the
/// endpoint from `name` and `sha256`, then verify the returned bytes locally.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ImmutableAssetDescriptor {
    pub name: String,
    pub sha256: String,
    pub url: String,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

/// The Git object formats supported by the design-history API.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum HistoryObjectFormat {
    Sha1,
    Sha256,
}

/// The identity echoed by every design-history response.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct HistoryRepositoryIdentity {
    pub run_id: String,
    pub project: String,
    pub object_format: HistoryObjectFormat,
}

/// A closed selector accepted by compare and merge-preview routes.
#[derive(Clone, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum HistorySelectorKind {
    Branch,
    Commit,
}

impl HistorySelectorKind {
    pub const fn as_str(&self) -> &'static str {
        match self {
            Self::Branch => "branch",
            Self::Commit => "commit",
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct HistorySelector {
    pub kind: HistorySelectorKind,
    pub value: String,
}

impl HistorySelector {
    pub fn branch(value: impl Into<String>) -> Self {
        Self {
            kind: HistorySelectorKind::Branch,
            value: value.into(),
        }
    }

    pub fn commit(value: impl Into<String>) -> Self {
        Self {
            kind: HistorySelectorKind::Commit,
            value: value.into(),
        }
    }
}

impl HistoryObjectFormat {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Sha1 => "sha1",
            Self::Sha256 => "sha256",
        }
    }

    pub const fn oid_length(self) -> usize {
        match self {
            Self::Sha1 => 40,
            Self::Sha256 => 64,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryBranch {
    pub name: String,
    pub tip: String,
    #[serde(default)]
    pub run_id: Option<String>,
    #[serde(default)]
    pub project: Option<String>,
    #[serde(default)]
    pub object_format: Option<HistoryObjectFormat>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryOverview {
    pub run_id: String,
    pub project: String,
    pub generation: String,
    pub active_branch: String,
    pub active_commit: String,
    pub authored_state_sha256: String,
    pub object_format: HistoryObjectFormat,
    pub oid_length: usize,
    pub sha256_enabled: bool,
    pub branches: Vec<HistoryBranch>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

impl HistoryOverview {
    pub fn repository_identity(&self) -> HistoryRepositoryIdentity {
        HistoryRepositoryIdentity {
            run_id: self.run_id.clone(),
            project: self.project.clone(),
            object_format: self.object_format,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryCommit {
    pub oid: String,
    pub parents: Vec<String>,
    #[serde(default)]
    pub branch: Option<String>,
    pub message: String,
    pub committed_at: String,
    #[serde(default)]
    pub created_at: Option<String>,
    #[serde(default)]
    pub actor: Option<Value>,
    #[serde(default)]
    pub source_generation: Option<String>,
    #[serde(default)]
    pub source_run_id: Option<String>,
    #[serde(default)]
    pub source_state_hash: Option<String>,
    pub authored_state_sha256: String,
    pub operation: String,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryLogResponse {
    pub run_id: String,
    pub project: String,
    pub object_format: HistoryObjectFormat,
    pub branch: String,
    pub commits: Vec<HistoryCommit>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryArtifactPointer {
    pub id: String,
    pub kind: String,
    pub sha256: String,
    #[serde(default)]
    pub size_bytes: Option<u64>,
    pub run: String,
    pub producer: String,
    #[serde(default)]
    pub source_generation: Option<String>,
    pub validation_status: String,
    #[serde(default)]
    pub availability: Option<HistoryByteAvailability>,
    #[serde(default)]
    pub measured_evidence_ids: Vec<String>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryInputArtifactPointer {
    pub id: String,
    pub kind: String,
    pub sha256: String,
    #[serde(default)]
    pub size_bytes: Option<u64>,
    pub path: String,
    #[serde(default)]
    pub availability: Option<HistoryByteAvailability>,
    #[serde(default)]
    pub provenance: Map<String, Value>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryCommitDetails {
    pub commit: String,
    pub parents: Vec<String>,
    pub project: String,
    pub run_id: String,
    pub object_format: HistoryObjectFormat,
    pub operation: String,
    #[serde(default)]
    pub created_at: Option<String>,
    #[serde(default)]
    pub actor: Option<Value>,
    #[serde(default)]
    pub source_run_id: Option<String>,
    #[serde(default)]
    pub source_generation: Option<String>,
    #[serde(default)]
    pub source_state_hash: Option<String>,
    pub authored_state_sha256: String,
    pub entity_count: usize,
    pub authored_entity_ids: Vec<String>,
    #[serde(default)]
    pub authored_entities: Vec<Value>,
    #[serde(default)]
    pub derived_entity_ids: Vec<String>,
    #[serde(default)]
    pub derived_entities: Vec<Value>,
    #[serde(default)]
    pub artifact_pointers: Vec<HistoryArtifactPointer>,
    #[serde(default)]
    pub input_artifact_pointers: Vec<HistoryInputArtifactPointer>,
    #[serde(default)]
    pub unsealed_artifact_ids: Vec<String>,
    #[serde(default)]
    pub invalidated_entities: Vec<String>,
    #[serde(default)]
    pub byte_availability: Option<HistoryByteAvailability>,
    #[serde(default)]
    pub metadata: Map<String, Value>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryFieldChange {
    pub path: String,
    #[serde(default)]
    pub old: Value,
    #[serde(default)]
    pub new: Value,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryEntityChange {
    pub id: String,
    pub fields: Vec<HistoryFieldChange>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryStateDiff {
    pub added: Vec<String>,
    pub removed: Vec<String>,
    pub changed: Vec<HistoryEntityChange>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryArtifactChange {
    pub id: String,
    #[serde(default)]
    pub before: Option<HistoryArtifactPointer>,
    #[serde(default)]
    pub after: Option<HistoryArtifactPointer>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryMeasurementChange {
    pub id: String,
    #[serde(default)]
    pub before: Option<Value>,
    #[serde(default)]
    pub after: Option<Value>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryComparison {
    pub run_id: String,
    pub project: String,
    pub object_format: HistoryObjectFormat,
    #[serde(default)]
    pub base_selector: Option<HistorySelector>,
    #[serde(default)]
    pub head_selector: Option<HistorySelector>,
    pub base_oid: String,
    pub head_oid: String,
    pub merge_bases: Vec<String>,
    pub authored_state_changed: bool,
    pub authored: HistoryStateDiff,
    pub derived: HistoryStateDiff,
    #[serde(default)]
    pub artifact_changes: Vec<HistoryArtifactChange>,
    #[serde(default)]
    pub measurement_changes: Vec<HistoryMeasurementChange>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryMergeConflict {
    pub entity_id: String,
    pub path: String,
    pub reason: String,
    #[serde(default)]
    pub base: Value,
    #[serde(default)]
    pub ours: Value,
    #[serde(default)]
    pub theirs: Value,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryMergePreview {
    pub base_commit: String,
    pub ours_commit: String,
    pub theirs_commit: String,
    pub clean: bool,
    #[serde(default)]
    pub conflicts: Vec<HistoryMergeConflict>,
    #[serde(default)]
    pub merged_entity_ids: Vec<String>,
    #[serde(default)]
    pub authored_state_sha256: Option<String>,
    #[serde(default)]
    pub invalidated_entities: Vec<String>,
    pub requires_regeneration: bool,
    pub run_id: String,
    pub project: String,
    pub object_format: HistoryObjectFormat,
    #[serde(default)]
    pub ours_selector: Option<HistorySelector>,
    #[serde(default)]
    pub theirs_selector: Option<HistorySelector>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryRestoreResponse {
    pub run_id: String,
    pub context_run: String,
    pub source_run: String,
    pub source_commit: String,
    pub branch: String,
    pub requires_regeneration: bool,
    pub project: String,
    pub object_format: HistoryObjectFormat,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HistoryByteAvailability {
    #[serde(default)]
    pub bytes_in_history: bool,
    #[serde(default)]
    pub local_backing_state: Option<String>,
    #[serde(default)]
    pub artifact_bytes_in_history: Option<bool>,
    #[serde(default)]
    pub input_bytes_in_history: Option<bool>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum RemoteTransport {
    File,
    Https,
    Ssh,
}

impl RemoteTransport {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::File => "file",
            Self::Https => "https",
            Self::Ssh => "ssh",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum RemoteAuthentication {
    #[serde(rename = "none")]
    None,
    #[serde(rename = "external-noninteractive-required")]
    ExternalNoninteractiveRequired,
    #[serde(rename = "trusted-host-and-agent-required")]
    TrustedHostAndAgentRequired,
}

impl RemoteAuthentication {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::None => "none",
            Self::ExternalNoninteractiveRequired => "external-noninteractive-required",
            Self::TrustedHostAndAgentRequired => "trusted-host-and-agent-required",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RemoteCapability {
    Available,
    AuthenticationRequired,
    CapabilityUnavailable,
}

impl RemoteCapability {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Available => "available",
            Self::AuthenticationRequired => "authentication_required",
            Self::CapabilityUnavailable => "capability_unavailable",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RemoteBranchState {
    Absent,
    RemoteOnly,
    Unpublished,
    UpToDate,
    Ahead,
    Behind,
    Diverged,
}

impl RemoteBranchState {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Absent => "absent",
            Self::RemoteOnly => "remote_only",
            Self::Unpublished => "unpublished",
            Self::UpToDate => "up_to_date",
            Self::Ahead => "ahead",
            Self::Behind => "behind",
            Self::Diverged => "diverged",
        }
    }
}

impl PartialEq<&str> for RemoteBranchState {
    fn eq(&self, other: &&str) -> bool {
        self.as_str() == *other
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum RemoteAction {
    Fetch,
    Publish,
    Push,
    Pull,
}

impl RemoteAction {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Fetch => "fetch",
            Self::Publish => "publish",
            Self::Push => "push",
            Self::Pull => "pull",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum RemoteOperationState {
    Queued,
    Running,
    Succeeded,
    Failed,
    Cancelled,
}

impl RemoteOperationState {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Queued => "queued",
            Self::Running => "running",
            Self::Succeeded => "succeeded",
            Self::Failed => "failed",
            Self::Cancelled => "cancelled",
        }
    }

    pub const fn is_terminal(self) -> bool {
        matches!(self, Self::Succeeded | Self::Failed | Self::Cancelled)
    }
}

impl PartialEq<&str> for RemoteOperationState {
    fn eq(&self, other: &&str) -> bool {
        self.as_str() == *other
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RemoteErrorCode {
    InvalidConfiguration,
    CapabilityUnavailable,
    AuthenticationRequired,
    RemoteUnreachable,
    RemoteRefMissing,
    Timeout,
    Cancelled,
    ObjectFormatMismatch,
    ProjectMismatch,
    HostileOrCorruptRemote,
    OversizedTransfer,
    RemoteMoved,
    StaleLease,
    NonFastForward,
    Diverged,
    VerificationFailed,
    LocalStorageFailure,
    OperationConflict,
    IdempotencyConflict,
    Interrupted,
}

impl RemoteErrorCode {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::InvalidConfiguration => "invalid_configuration",
            Self::CapabilityUnavailable => "capability_unavailable",
            Self::AuthenticationRequired => "authentication_required",
            Self::RemoteUnreachable => "remote_unreachable",
            Self::RemoteRefMissing => "remote_ref_missing",
            Self::Timeout => "timeout",
            Self::Cancelled => "cancelled",
            Self::ObjectFormatMismatch => "object_format_mismatch",
            Self::ProjectMismatch => "project_mismatch",
            Self::HostileOrCorruptRemote => "hostile_or_corrupt_remote",
            Self::OversizedTransfer => "oversized_transfer",
            Self::RemoteMoved => "remote_moved",
            Self::StaleLease => "stale_lease",
            Self::NonFastForward => "non_fast_forward",
            Self::Diverged => "diverged",
            Self::VerificationFailed => "verification_failed",
            Self::LocalStorageFailure => "local_storage_failure",
            Self::OperationConflict => "operation_conflict",
            Self::IdempotencyConflict => "idempotency_conflict",
            Self::Interrupted => "interrupted",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RemoteSyncOutcome {
    Succeeded,
    InvalidConfiguration,
    CapabilityUnavailable,
    AuthenticationRequired,
    RemoteUnreachable,
    RemoteRefMissing,
    Timeout,
    Cancelled,
    ObjectFormatMismatch,
    ProjectMismatch,
    HostileOrCorruptRemote,
    OversizedTransfer,
    RemoteMoved,
    StaleLease,
    NonFastForward,
    Diverged,
    VerificationFailed,
    LocalStorageFailure,
    OperationConflict,
    IdempotencyConflict,
    Interrupted,
}

impl RemoteSyncOutcome {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Succeeded => "succeeded",
            Self::InvalidConfiguration => "invalid_configuration",
            Self::CapabilityUnavailable => "capability_unavailable",
            Self::AuthenticationRequired => "authentication_required",
            Self::RemoteUnreachable => "remote_unreachable",
            Self::RemoteRefMissing => "remote_ref_missing",
            Self::Timeout => "timeout",
            Self::Cancelled => "cancelled",
            Self::ObjectFormatMismatch => "object_format_mismatch",
            Self::ProjectMismatch => "project_mismatch",
            Self::HostileOrCorruptRemote => "hostile_or_corrupt_remote",
            Self::OversizedTransfer => "oversized_transfer",
            Self::RemoteMoved => "remote_moved",
            Self::StaleLease => "stale_lease",
            Self::NonFastForward => "non_fast_forward",
            Self::Diverged => "diverged",
            Self::VerificationFailed => "verification_failed",
            Self::LocalStorageFailure => "local_storage_failure",
            Self::OperationConflict => "operation_conflict",
            Self::IdempotencyConflict => "idempotency_conflict",
            Self::Interrupted => "interrupted",
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RemoteSyncStamp {
    pub operation_id: String,
    pub action: RemoteAction,
    pub at: String,
    pub result: RemoteSyncOutcome,
    pub branch_count: u64,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RemoteConfiguration {
    pub name: String,
    pub transport: RemoteTransport,
    pub display_url: String,
    pub authentication: RemoteAuthentication,
    pub capability: RemoteCapability,
    pub revision: u64,
    #[serde(deserialize_with = "deserialize_required_nullable")]
    pub last_attempt: Option<RemoteSyncStamp>,
    #[serde(deserialize_with = "deserialize_required_nullable")]
    pub last_success: Option<RemoteSyncStamp>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RemoteBranchStatus {
    pub remote: String,
    pub branch: String,
    #[serde(deserialize_with = "deserialize_required_nullable")]
    pub local_tip: Option<String>,
    #[serde(deserialize_with = "deserialize_required_nullable")]
    pub remote_tip: Option<String>,
    pub state: RemoteBranchState,
    pub ahead: u64,
    pub behind: u64,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

fn deserialize_required_nullable<'de, D, T>(deserializer: D) -> Result<Option<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    Option::<T>::deserialize(deserializer)
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RemoteOperationRequest {
    #[serde(deserialize_with = "deserialize_required_nullable")]
    pub branch: Option<String>,
    pub prune: bool,
    pub expected_remote_revision: u64,
    #[serde(deserialize_with = "deserialize_required_nullable")]
    pub expected_remote_tip: Option<String>,
    #[serde(deserialize_with = "deserialize_required_nullable")]
    pub expected_local_tip: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RemoteOperationResult {
    pub operation_id: String,
    pub action: RemoteAction,
    pub remote: String,
    pub branches: Vec<RemoteBranchStatus>,
    pub updated_tracking_refs: Vec<String>,
    pub pruned_tracking_refs: Vec<String>,
    pub local_branch_updated: bool,
    pub remote_branch_updated: bool,
    #[serde(deserialize_with = "deserialize_required_nullable")]
    pub atomic_transport: Option<bool>,
    pub reconciled_after_interrupt: bool,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RemoteOperationError {
    pub code: RemoteErrorCode,
    pub message: String,
    #[serde(default)]
    pub details: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RemoteOperation {
    pub id: String,
    pub run_id: String,
    pub project: String,
    pub project_id: String,
    pub object_format: HistoryObjectFormat,
    pub action: RemoteAction,
    pub remote: String,
    pub request: RemoteOperationRequest,
    pub state: RemoteOperationState,
    pub cancel_requested: bool,
    pub created_at: String,
    pub updated_at: String,
    #[serde(deserialize_with = "deserialize_required_nullable")]
    pub result: Option<RemoteOperationResult>,
    #[serde(deserialize_with = "deserialize_required_nullable")]
    pub error: Option<RemoteOperationError>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct RemoteOperationAcceptance {
    pub operation: RemoteOperation,
    pub idempotent_replay: bool,
    pub location: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct RemoteFetchRequest {
    pub idempotency_key: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub branch: Option<String>,
    pub prune: bool,
    pub expected_remote_revision: u64,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct RemotePublishRequest {
    pub idempotency_key: String,
    pub branch: String,
    pub expected_local_tip: String,
    pub expected_remote_revision: u64,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct RemotePushRequest {
    pub idempotency_key: String,
    pub branch: String,
    pub expected_local_tip: String,
    pub expected_remote_tip: String,
    pub expected_remote_revision: u64,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct RemotePullRequest {
    pub idempotency_key: String,
    pub branch: String,
    pub expected_local_tip: String,
    pub expected_remote_revision: u64,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct CreateLocalRemoteRequest {
    pub remote_branch: String,
    pub local_branch: String,
    pub expected_remote_tip: String,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct RemoteMergePreviewRequest {
    pub local_branch: String,
    pub remote_branch: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PartSummary {
    pub id: String,
    pub name: String,
    pub kind: String,
    pub disposition: String,
    pub qty: u64,
    #[serde(default)]
    pub material: Option<String>,
    #[serde(default)]
    pub vendor: Option<String>,
    #[serde(default)]
    pub mpn: Option<String>,
    #[serde(default)]
    pub spec: Option<String>,
    #[serde(default)]
    pub cad: Vec<String>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PartsResponse {
    pub generation: String,
    pub parts: Vec<PartSummary>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct CheckResult {
    pub id: String,
    pub check: String,
    pub severity: String,
    pub status: String,
    #[serde(default)]
    pub target: Map<String, Value>,
    #[serde(default)]
    pub run: Option<String>,
    #[serde(default)]
    pub generation: Option<String>,
    #[serde(default)]
    pub producer: Option<String>,
    #[serde(default)]
    pub measured: Value,
    #[serde(default)]
    pub expected: Value,
    #[serde(default)]
    pub tolerance: Value,
    #[serde(default)]
    pub message: Option<String>,
    #[serde(default)]
    pub suggested_fix: Option<String>,
    #[serde(default)]
    pub requires_geometry_evidence: bool,
    #[serde(default)]
    pub evidence: Vec<Value>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RequirementCheck {
    pub id: String,
    pub kind: String,
    pub text: String,
    #[serde(default)]
    pub verified_by: Vec<String>,
    #[serde(default)]
    pub applies_to: Vec<String>,
    #[serde(default)]
    pub unverifiable: Value,
    pub status: String,
    #[serde(default)]
    pub evidence: Vec<CheckResult>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ChecksResponse {
    pub generation: String,
    pub requirements: Vec<RequirementCheck>,
    pub results: Vec<CheckResult>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EditTarget {
    pub entity: String,
    pub component: String,
    pub label: String,
    pub field: String,
    pub value: Value,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EditTargetsResponse {
    pub generation: String,
    pub targets: Vec<EditTarget>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Edit {
    pub entity: String,
    pub field: String,
    #[serde(rename = "new")]
    pub new_value: Value,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ApiErrorEnvelope {
    #[serde(default)]
    pub detail: Value,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

impl ApiErrorEnvelope {
    pub(crate) fn from_body(bytes: &[u8]) -> Self {
        let Ok(Value::Object(mut body)) = serde_json::from_slice(bytes) else {
            return Self {
                detail: Value::String(String::from_utf8_lossy(bytes).into_owned()),
                extra: BTreeMap::new(),
            };
        };
        let detail = body
            .remove("detail")
            .filter(|value| !value.is_null())
            .or_else(|| body.get("error").cloned())
            .unwrap_or(Value::Null);
        Self {
            detail,
            extra: body.into_iter().collect(),
        }
    }

    /// A stable error code from either FastAPI's `detail` object or the
    /// runtime's top-level `error` object.
    pub fn code(&self) -> Option<&str> {
        self.detail.get("code").and_then(Value::as_str)
    }

    pub fn message(&self) -> Option<&str> {
        self.detail.get("message").and_then(Value::as_str)
    }
}

#[cfg(test)]
mod universal_contract_tests {
    use super::{
        ReleaseAuthorityStatus, RunRecord, UniversalProjectDocument,
        VerifiedReleaseAuthorityProjection,
    };
    use serde_json::Value;

    fn engineering_program_fixture() -> Value {
        serde_json::from_str(include_str!("../tests/fixtures/engineering_program.json"))
            .expect("engineering program fixture JSON")
    }

    fn release_status_fixture(status: &str) -> Value {
        let digest = "a".repeat(64);
        let origin = serde_json::json!({
            "generation": "ver-0002",
            "parent_generation": "ver-0001",
            "state_hash": "b".repeat(64),
            "created_at": "2026-07-26T12:00:00Z",
        });
        let withdrawal_origin = serde_json::json!({
            "generation": "ver-0003",
            "parent_generation": "ver-0002",
            "state_hash": "c".repeat(64),
            "created_at": "2026-07-26T13:00:00Z",
        });
        let authorized = status == "authorized";
        serde_json::json!({
            "baseline": {
                "project_id": "project-1", "state_id": "state-1", "generation": "ver-0001",
                "revision_id": "revision-1", "state_hash": digest,
                "reviewed_generation_state_hash": "a".repeat(64),
            },
            "decision_status": {},
            "authority_status": status,
            "authorization": if authorized { serde_json::json!({
                "id": "rel-1", "authorization_hash": "d".repeat(64),
                "project_id": "project-1", "revision_id": "revision-1",
                "reviewed_generation_id": "ver-0001",
                "reviewed_generation_state_hash": "a".repeat(64),
                "verified_state_id": "state-1", "verified_state_hash": "a".repeat(64),
            }) } else { Value::Null },
            "projection": if authorized { serde_json::json!({
                "status": "authorized", "authorization_id": "rel-1",
                "authorization_hash": "d".repeat(64), "authorization_generation": "ver-0002",
                "withdrawal_id": null, "withdrawal_hash": null, "withdrawal_generation": null,
                "in_sync": true,
            }) } else if status == "withdrawn" { serde_json::json!({
                "status": "withdrawn", "authorization_id": "rel-1",
                "authorization_hash": "d".repeat(64), "authorization_generation": "ver-0002",
                "withdrawal_id": "rwd-1", "withdrawal_hash": "e".repeat(64),
                "withdrawal_generation": "ver-0003", "in_sync": true,
            }) } else { serde_json::json!({
                "status": "reviewing", "authorization_id": null, "authorization_hash": null,
                "authorization_generation": null, "withdrawal_id": null, "withdrawal_hash": null,
                "withdrawal_generation": null, "in_sync": true,
            }) },
            "authorization_origin": if status == "reviewing" { Value::Null } else { origin },
            "withdrawal_origin": if status == "withdrawn" { withdrawal_origin } else { Value::Null },
        })
    }

    #[test]
    fn verified_release_authority_requires_exact_server_provenance() {
        let authority: VerifiedReleaseAuthorityProjection =
            serde_json::from_value(release_status_fixture("authorized")).unwrap();
        assert_eq!(
            authority.authority_status,
            ReleaseAuthorityStatus::Authorized
        );
        assert_eq!(
            authority.audit.authorization_origin.unwrap().generation,
            "ver-0002"
        );

        let mut mismatched = release_status_fixture("authorized");
        mismatched["authorization"]["verified_state_hash"] = Value::String("f".repeat(64));
        assert!(serde_json::from_value::<VerifiedReleaseAuthorityProjection>(mismatched).is_err());

        let mut missing_origin = release_status_fixture("authorized");
        missing_origin["authorization_origin"] = Value::Null;
        assert!(
            serde_json::from_value::<VerifiedReleaseAuthorityProjection>(missing_origin).is_err()
        );

        let mut malformed_timestamp = release_status_fixture("authorized");
        malformed_timestamp["authorization_origin"]["created_at"] =
            Value::String("not-a-time".into());
        assert!(
            serde_json::from_value::<VerifiedReleaseAuthorityProjection>(malformed_timestamp)
                .is_err()
        );
    }

    #[test]
    fn verified_release_authority_must_match_present_run_identity_pins() {
        let authority: VerifiedReleaseAuthorityProjection =
            serde_json::from_value(release_status_fixture("authorized")).unwrap();
        let run: RunRecord = serde_json::from_value(serde_json::json!({
            "id": "run-1", "status": "completed",
            "universal_project_id": "state-1",
            "universal_generation": "ver-0001",
            "universal_revision_id": "revision-1",
            "universal_state_hash": "a".repeat(64),
        }))
        .unwrap();
        assert!(authority.validate_run_baseline(&run).is_ok());

        let forged_run: RunRecord = serde_json::from_value(serde_json::json!({
            "id": "run-1", "status": "completed",
            "universal_project_id": "other-state",
        }))
        .unwrap();
        assert!(authority.validate_run_baseline(&forged_run).is_err());
    }

    #[test]
    fn withdrawn_release_authority_never_decodes_as_authorized() {
        let authority: VerifiedReleaseAuthorityProjection =
            serde_json::from_value(release_status_fixture("withdrawn")).unwrap();
        assert_eq!(
            authority.authority_status,
            ReleaseAuthorityStatus::Withdrawn
        );
        assert!(authority.authorization.is_none());
        assert!(authority.audit.withdrawal_origin.is_some());
    }

    #[test]
    fn universal_document_preserves_unknown_fields_losslessly() {
        let source = serde_json::json!({
            "contract_id": "lattice.universal-mechanical-engineering-project",
            "contract_version": "1.0.0",
            "spec": {"original_user_request": "Design an unfamiliar mechanism"},
            "graph": {"nodes": []},
            "future_solver_state": {"kind": "extension", "value": 42}
        });
        let document: UniversalProjectDocument =
            serde_json::from_value(source.clone()).expect("compatible document");
        let encoded = serde_json::to_value(document).expect("round trip");
        assert_eq!(encoded, source);
        assert!(serde_json::from_value::<UniversalProjectDocument>(encoded)
            .expect("legacy document remains compatible")
            .engineering_program()
            .is_none());
    }

    #[test]
    fn universal_document_rejects_incompatible_contract() {
        let result = serde_json::from_value::<UniversalProjectDocument>(serde_json::json!({
            "contract_id": "something-else",
            "contract_version": "1.0.0",
            "spec": {},
            "graph": {}
        }));
        assert!(result.is_err());
    }

    #[test]
    fn engineering_program_projection_is_bounded_typed_and_lossless() {
        let source = engineering_program_fixture();
        let document: UniversalProjectDocument =
            serde_json::from_value(source.clone()).expect("compatible program");
        let projection = document
            .engineering_program()
            .expect("engineering program projection");

        assert_eq!(projection.program_id, "program-fixture");
        assert_eq!(projection.lifecycle.len(), 15);
        assert_eq!(projection.checkpoint_counts.completed, 1);
        assert_eq!(projection.checkpoint_counts.not_applicable, 1);
        assert_eq!(projection.checkpoint_counts.completed_partial, 0);
        assert_eq!(projection.checkpoint_counts.blocked, 1);
        assert_eq!(projection.checkpoint_counts.refused, 0);
        assert_eq!(projection.checkpoint_counts.executed, 0);
        assert_eq!(projection.checkpoint_counts.reused, 0);
        assert_eq!(projection.checkpoint_counts.pending, 12);
        assert_eq!(projection.checkpoint_counts.unknown, 0);
        assert_eq!(projection.work_package_total, 1);
        assert_eq!(projection.requirement_graph.requirement_count, 1);
        assert_eq!(projection.analysis_graph.claim_count, 1);
        assert_eq!(projection.product_definition_graph.interface_count, 2);
        assert_eq!(projection.claim_evidence_graph.passed_claim_count, 1);
        assert_eq!(
            projection.claim_evidence_graph.truth_state_counts["solver"],
            1
        );
        assert_eq!(projection.competency.requirement_total, 1);
        assert_eq!(projection.competency.requirements[0].required_level, 3);
        assert_eq!(
            projection.competency.requirements[0].program_declared_assessed_level,
            Some(2)
        );
        assert_eq!(projection.competency.gap_total, 1);
        assert_eq!(projection.capabilities.record_total, 1);
        assert_eq!(projection.capabilities.available_count, 1);
        assert_eq!(projection.capabilities.acquisition_request_count, 1);
        assert_eq!(projection.capabilities.records[0].limitation_total, 10);
        assert_eq!(projection.capabilities.records[0].limitations.len(), 8);
        assert_eq!(projection.notebook_actions[0].sequence, 2);
        assert_eq!(projection.risk_total, 1);
        assert_eq!(projection.configuration_total, 1);
        assert_eq!(
            projection.release_boundaries[0].program_declared_status,
            "draft"
        );
        assert_eq!(projection.invalidation_total, 1);
        assert_eq!(projection.stale_record_count, 1);

        let encoded = serde_json::to_value(document).expect("lossless round trip");
        assert_eq!(encoded, source);
        assert_eq!(
            encoded["engineering_program"]["future_program_extension"]["solver_queue_depth"],
            3
        );
        assert_eq!(
            encoded["engineering_program"]["capability_registry"]["records"][0]
                ["future_capability_extension"]["value"],
            42
        );
    }

    #[test]
    fn engineering_program_projection_caps_rows_but_retains_totals() {
        let mut source = engineering_program_fixture();
        let packages = source["engineering_program"]["work_packages"]
            .as_array_mut()
            .expect("work packages");
        let seed = packages[0].clone();
        for index in 1..20 {
            let mut value = seed.clone();
            value["id"] = Value::String(format!("work-analysis-{index}"));
            packages.push(value);
        }
        let document: UniversalProjectDocument =
            serde_json::from_value(source).expect("bounded program");
        let projection = document.engineering_program().expect("projection");
        assert_eq!(projection.work_package_total, 20);
        assert_eq!(projection.work_packages.len(), 16);
    }

    #[test]
    fn engineering_program_malformed_bounded_fields_fail_closed() {
        let mutations: &[(&[&str], Value)] = &[
            (
                &[
                    "engineering_program",
                    "lifecycle_checkpoints",
                    "0",
                    "sequence",
                ],
                Value::String("1".into()),
            ),
            (
                &[
                    "engineering_program",
                    "competency_graph",
                    "requirements",
                    "0",
                    "gap",
                ],
                Value::from(5),
            ),
            (
                &[
                    "engineering_program",
                    "claim_evidence_graph",
                    "claims",
                    "0",
                    "truth_state",
                ],
                Value::String("future_unverified_truth".into()),
            ),
            (
                &[
                    "engineering_program",
                    "capability_registry",
                    "records",
                    "0",
                    "acquisition",
                    "approval_required",
                ],
                Value::String("yes".into()),
            ),
            (
                &[
                    "engineering_program",
                    "notebook",
                    "entries",
                    "1",
                    "sequence",
                ],
                Value::from(1),
            ),
        ];
        for (path, replacement) in mutations {
            let mut source = engineering_program_fixture();
            replace_path(&mut source, path, replacement.clone());
            assert!(
                serde_json::from_value::<UniversalProjectDocument>(source).is_err(),
                "mutation at {path:?} must fail closed"
            );
        }
    }

    fn replace_path(root: &mut Value, path: &[&str], replacement: Value) {
        let (leaf, parents) = path.split_last().expect("non-empty path");
        let mut value = root;
        for key in parents {
            value = if let Ok(index) = key.parse::<usize>() {
                &mut value[index]
            } else {
                &mut value[*key]
            };
        }
        if let Ok(index) = leaf.parse::<usize>() {
            value[index] = replacement;
        } else {
            value[*leaf] = replacement;
        }
    }
}
