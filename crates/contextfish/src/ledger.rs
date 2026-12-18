//! Bounded per-project cache with exact provenance revalidation.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use serde::{Deserialize, Serialize};

use crate::identity::{IdentityError, Sha256, Signature64};
use crate::model::{ActionId, CandidateId, EvidenceId, ObservationId, PieceId};

pub const LEDGER_SCHEMA_VERSION: &str = "contextfish.ledger.v1";

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct LedgerConfig {
    pub max_records: usize,
    pub max_bytes: u64,
}

impl Default for LedgerConfig {
    fn default() -> Self {
        Self {
            max_records: 16_384,
            max_bytes: 64 * 1_048_576,
        }
    }
}

impl LedgerConfig {
    pub fn validate(self) -> Result<(), LedgerError> {
        if self.max_records == 0
            || self.max_records > 1_000_000
            || self.max_bytes == 0
            || self.max_bytes > 4 * 1_024 * 1_024 * 1_024
        {
            return Err(LedgerError::InvalidConfig);
        }
        Ok(())
    }
}

/// Determines which changing identity components participate in a cache key.
#[derive(Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum CacheScope {
    /// May cross world changes after every exact source/dependency revalidates.
    Source,
    /// Requires the exact task and world in which the record was produced.
    Task,
    /// Requires exact world, task when present, and position digest.
    Position,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum LedgerRecordKind {
    Candidate,
    Observation,
    Aggregate,
    Search,
    Negative,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum NegativeResult {
    NotFoundUnderScope,
}

/// Query/effort boundary which turns a negative observation into a bounded
/// statement rather than a universal absence claim.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct NegativeQuery {
    pub query_scope_sha256: Sha256,
    pub effort_limit: u64,
}

/// One source or dependency binding which must be revalidated byte-for-byte.
#[derive(Clone, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ExactBinding {
    pub binding_id: String,
    pub content_sha256: Sha256,
    pub metadata_sha256: Sha256,
}

/// Versioned producers which influence interpretation of a cached payload.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ProducerBindings {
    pub schema_version: String,
    pub producers: BTreeMap<String, String>,
}

impl Default for ProducerBindings {
    fn default() -> Self {
        Self {
            schema_version: "contextfish.producers.v1".to_owned(),
            producers: BTreeMap::from([(
                "contextfish".to_owned(),
                env!("CARGO_PKG_VERSION").to_owned(),
            )]),
        }
    }
}

/// Sanitized cache payloads. Bodies, paths, arguments, and descriptions have
/// no representation in this enum.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum LedgerPayload {
    Candidate {
        candidate_id: CandidateId,
        piece_id: PieceId,
        evidence_id: EvidenceId,
        descriptor_sha256: Sha256,
        action_ids: Vec<ActionId>,
    },
    Observation {
        observation_id: ObservationId,
        action_id: ActionId,
        outcome_sha256: Sha256,
    },
    Aggregate {
        aggregate_id: String,
        member_ids: Vec<String>,
        members_sha256: Sha256,
        aggregation_rule_version: String,
    },
    Search {
        position_sha256: Sha256,
        result_sha256: Sha256,
        ranked_action_ids: Vec<ActionId>,
    },
    Negative {
        query_scope_sha256: Sha256,
        inspected_source_ids: Vec<String>,
        inspected_count: u64,
        effort_limit: u64,
        result: NegativeResult,
    },
}

impl LedgerPayload {
    #[must_use]
    pub const fn record_kind(&self) -> LedgerRecordKind {
        match self {
            Self::Candidate { .. } => LedgerRecordKind::Candidate,
            Self::Observation { .. } => LedgerRecordKind::Observation,
            Self::Aggregate { .. } => LedgerRecordKind::Aggregate,
            Self::Search { .. } => LedgerRecordKind::Search,
            Self::Negative { .. } => LedgerRecordKind::Negative,
        }
    }

    fn validate(&self) -> Result<(), LedgerError> {
        match self {
            Self::Candidate { action_ids, .. }
            | Self::Search {
                ranked_action_ids: action_ids,
                ..
            } => {
                if action_ids.len() > 16_384 || !action_ids.windows(2).all(|pair| pair[0] < pair[1])
                {
                    return Err(LedgerError::NonCanonical("action_ids"));
                }
            }
            Self::Observation { .. } => {}
            Self::Aggregate {
                aggregate_id,
                member_ids,
                aggregation_rule_version,
                members_sha256,
            } => {
                validate_stable_text("aggregate_id", aggregate_id)?;
                validate_stable_text("aggregation_rule_version", aggregation_rule_version)?;
                if member_ids.is_empty()
                    || member_ids.len() > 4_096
                    || !member_ids.windows(2).all(|pair| pair[0] < pair[1])
                {
                    return Err(LedgerError::NonCanonical("aggregate member_ids"));
                }
                for member_id in member_ids {
                    validate_stable_text("aggregate member_id", member_id)?;
                }
                let expected =
                    Sha256::digest_serializable(&(aggregation_rule_version.as_str(), member_ids))?;
                if &expected != members_sha256 {
                    return Err(LedgerError::HashMismatch("aggregate members"));
                }
            }
            Self::Negative {
                inspected_source_ids,
                inspected_count,
                effort_limit,
                ..
            } => {
                if inspected_source_ids.is_empty()
                    || inspected_source_ids.len() > 4_096
                    || !inspected_source_ids
                        .windows(2)
                        .all(|pair| pair[0] < pair[1])
                    || *inspected_count != inspected_source_ids.len() as u64
                    || *effort_limit == 0
                    || *inspected_count > *effort_limit
                    || *effort_limit > 1_000_000_000
                {
                    return Err(LedgerError::InvalidNegativeRecord);
                }
                for source_id in inspected_source_ids {
                    validate_stable_text("negative inspected_source_id", source_id)?;
                }
            }
        }
        Ok(())
    }
}

/// Exact lookup material. `index_signature` is only a bucket hint.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct LedgerLookup {
    pub project_sha256: Sha256,
    pub index_signature: Signature64,
    pub kind: LedgerRecordKind,
    pub scope: CacheScope,
    pub subject_id: String,
    pub world_sha256: Sha256,
    pub task_sha256: Option<Sha256>,
    pub position_sha256: Option<Sha256>,
    pub policy_sha256: Sha256,
    pub producer_bindings: ProducerBindings,
    pub evidence_epoch: Option<u64>,
    pub action_precondition_sha256: Option<Sha256>,
    pub negative_query: Option<NegativeQuery>,
    pub source_bindings: Vec<ExactBinding>,
    pub dependency_bindings: Vec<ExactBinding>,
}

impl LedgerLookup {
    #[must_use]
    pub fn source_scoped(
        project_sha256: Sha256,
        kind: LedgerRecordKind,
        subject_id: String,
        world_sha256: Sha256,
        policy_sha256: Sha256,
        source_bindings: Vec<ExactBinding>,
    ) -> Self {
        let index_signature = Signature64::atom("ledger.subject", subject_id.as_bytes());
        Self {
            project_sha256,
            index_signature,
            kind,
            scope: CacheScope::Source,
            subject_id,
            world_sha256,
            task_sha256: None,
            position_sha256: None,
            policy_sha256,
            producer_bindings: ProducerBindings::default(),
            evidence_epoch: None,
            action_precondition_sha256: None,
            negative_query: None,
            source_bindings,
            dependency_bindings: Vec::new(),
        }
    }

    pub fn validate(&self) -> Result<(), LedgerError> {
        validate_stable_text("subject_id", &self.subject_id)?;
        validate_producers(&self.producer_bindings)?;
        validate_bindings(&self.source_bindings, "source_bindings")?;
        validate_bindings(&self.dependency_bindings, "dependency_bindings")?;
        let source_ids = self
            .source_bindings
            .iter()
            .map(|binding| binding.binding_id.as_str())
            .collect::<BTreeSet<_>>();
        if self
            .dependency_bindings
            .iter()
            .any(|binding| source_ids.contains(binding.binding_id.as_str()))
        {
            return Err(LedgerError::DuplicateBinding);
        }
        if (self.kind == LedgerRecordKind::Negative) != self.negative_query.is_some() {
            return Err(LedgerError::InvalidNegativeRecord);
        }
        if self
            .negative_query
            .as_ref()
            .is_some_and(|query| query.effort_limit == 0 || query.effort_limit > 1_000_000_000)
        {
            return Err(LedgerError::InvalidNegativeRecord);
        }
        match self.scope {
            CacheScope::Source => {
                if self.position_sha256.is_some()
                    || self.task_sha256.is_some()
                    || (self.source_bindings.is_empty() && self.dependency_bindings.is_empty())
                {
                    return Err(LedgerError::InvalidScope);
                }
            }
            CacheScope::Task => {
                if self.task_sha256.is_none() || self.position_sha256.is_some() {
                    return Err(LedgerError::InvalidScope);
                }
            }
            CacheScope::Position => {
                if self.position_sha256.is_none() {
                    return Err(LedgerError::InvalidScope);
                }
            }
        }
        Ok(())
    }

    pub fn cache_key_sha256(&self) -> Result<Sha256, LedgerError> {
        self.validate()?;
        Ok(Sha256::digest_serializable(&CacheKeyProjection::from(
            self,
        ))?)
    }
}

#[derive(Serialize)]
struct CacheKeyProjection<'a> {
    schema_version: &'static str,
    project_sha256: &'a Sha256,
    kind: LedgerRecordKind,
    scope: CacheScope,
    subject_id: &'a str,
    world_sha256: Option<&'a Sha256>,
    task_sha256: &'a Option<Sha256>,
    position_sha256: &'a Option<Sha256>,
    policy_sha256: &'a Sha256,
    producer_bindings: &'a ProducerBindings,
    evidence_epoch: Option<u64>,
    action_precondition_sha256: &'a Option<Sha256>,
    negative_query: &'a Option<NegativeQuery>,
    source_bindings: &'a [ExactBinding],
    dependency_bindings: &'a [ExactBinding],
}

impl<'a> From<&'a LedgerLookup> for CacheKeyProjection<'a> {
    fn from(lookup: &'a LedgerLookup) -> Self {
        Self {
            schema_version: LEDGER_SCHEMA_VERSION,
            project_sha256: &lookup.project_sha256,
            kind: lookup.kind,
            scope: lookup.scope,
            subject_id: &lookup.subject_id,
            world_sha256: (lookup.scope != CacheScope::Source).then_some(&lookup.world_sha256),
            task_sha256: &lookup.task_sha256,
            position_sha256: &lookup.position_sha256,
            policy_sha256: &lookup.policy_sha256,
            producer_bindings: &lookup.producer_bindings,
            evidence_epoch: lookup.evidence_epoch,
            action_precondition_sha256: &lookup.action_precondition_sha256,
            negative_query: &lookup.negative_query,
            source_bindings: &lookup.source_bindings,
            dependency_bindings: &lookup.dependency_bindings,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct LedgerRecordInput {
    pub lookup: LedgerLookup,
    pub payload: LedgerPayload,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct LedgerRecord {
    pub schema_version: String,
    pub record_id: Sha256,
    pub cache_key_sha256: Sha256,
    pub project_sha256: Sha256,
    pub index_signature: Signature64,
    pub kind: LedgerRecordKind,
    pub scope: CacheScope,
    pub subject_id: String,
    pub origin_world_sha256: Sha256,
    pub task_sha256: Option<Sha256>,
    pub position_sha256: Option<Sha256>,
    pub policy_sha256: Sha256,
    pub producer_bindings: ProducerBindings,
    pub evidence_epoch: Option<u64>,
    pub action_precondition_sha256: Option<Sha256>,
    pub negative_query: Option<NegativeQuery>,
    pub source_bindings: Vec<ExactBinding>,
    pub dependency_bindings: Vec<ExactBinding>,
    pub payload_sha256: Sha256,
    pub payload: LedgerPayload,
    pub byte_len: u64,
    pub inserted_seq: u64,
    pub last_access_seq: u64,
}

impl LedgerRecord {
    fn from_input(input: LedgerRecordInput) -> Result<Self, LedgerError> {
        input.lookup.validate()?;
        input.payload.validate()?;
        if input.lookup.kind != input.payload.record_kind() {
            return Err(LedgerError::PayloadKindMismatch);
        }
        if let LedgerPayload::Negative {
            query_scope_sha256,
            inspected_source_ids,
            effort_limit,
            ..
        } = &input.payload
        {
            let query = input
                .lookup
                .negative_query
                .as_ref()
                .ok_or(LedgerError::InvalidNegativeRecord)?;
            if query.query_scope_sha256 != *query_scope_sha256
                || query.effort_limit != *effort_limit
                || !negative_sources_match(inspected_source_ids, &input.lookup.source_bindings)
            {
                return Err(LedgerError::InvalidNegativeRecord);
            }
        }
        let cache_key_sha256 = input.lookup.cache_key_sha256()?;
        let payload_sha256 = Sha256::digest_serializable(&input.payload)?;
        let record_id = Sha256::digest_serializable(&(
            LEDGER_SCHEMA_VERSION,
            &cache_key_sha256,
            &payload_sha256,
        ))?;
        let mut record = Self {
            schema_version: LEDGER_SCHEMA_VERSION.to_owned(),
            record_id,
            cache_key_sha256,
            project_sha256: input.lookup.project_sha256,
            index_signature: input.lookup.index_signature,
            kind: input.lookup.kind,
            scope: input.lookup.scope,
            subject_id: input.lookup.subject_id,
            origin_world_sha256: input.lookup.world_sha256,
            task_sha256: input.lookup.task_sha256,
            position_sha256: input.lookup.position_sha256,
            policy_sha256: input.lookup.policy_sha256,
            producer_bindings: input.lookup.producer_bindings,
            evidence_epoch: input.lookup.evidence_epoch,
            action_precondition_sha256: input.lookup.action_precondition_sha256,
            negative_query: input.lookup.negative_query,
            source_bindings: input.lookup.source_bindings,
            dependency_bindings: input.lookup.dependency_bindings,
            payload_sha256,
            payload: input.payload,
            byte_len: 0,
            inserted_seq: 0,
            last_access_seq: 0,
        };
        record.byte_len =
            crate::identity::canonical_json_bytes(&RecordSizeProjection::from(&record))?.len()
                as u64;
        Ok(record)
    }

    fn as_lookup(&self, world_sha256: Sha256) -> LedgerLookup {
        LedgerLookup {
            project_sha256: self.project_sha256.clone(),
            index_signature: self.index_signature,
            kind: self.kind,
            scope: self.scope,
            subject_id: self.subject_id.clone(),
            world_sha256,
            task_sha256: self.task_sha256.clone(),
            position_sha256: self.position_sha256.clone(),
            policy_sha256: self.policy_sha256.clone(),
            producer_bindings: self.producer_bindings.clone(),
            evidence_epoch: self.evidence_epoch,
            action_precondition_sha256: self.action_precondition_sha256.clone(),
            negative_query: self.negative_query.clone(),
            source_bindings: self.source_bindings.clone(),
            dependency_bindings: self.dependency_bindings.clone(),
        }
    }

    fn validate(&self) -> Result<(), LedgerError> {
        if self.schema_version != LEDGER_SCHEMA_VERSION {
            return Err(LedgerError::UnsupportedSchema(self.schema_version.clone()));
        }
        self.payload.validate()?;
        if self.kind != self.payload.record_kind() {
            return Err(LedgerError::PayloadKindMismatch);
        }
        if let LedgerPayload::Negative {
            query_scope_sha256,
            inspected_source_ids,
            effort_limit,
            ..
        } = &self.payload
        {
            let query = self
                .negative_query
                .as_ref()
                .ok_or(LedgerError::InvalidNegativeRecord)?;
            if query.query_scope_sha256 != *query_scope_sha256
                || query.effort_limit != *effort_limit
                || !negative_sources_match(inspected_source_ids, &self.source_bindings)
            {
                return Err(LedgerError::InvalidNegativeRecord);
            }
        }
        let lookup = self.as_lookup(self.origin_world_sha256.clone());
        if lookup.cache_key_sha256()? != self.cache_key_sha256 {
            return Err(LedgerError::HashMismatch("cache key"));
        }
        let payload_sha256 = Sha256::digest_serializable(&self.payload)?;
        if payload_sha256 != self.payload_sha256 {
            return Err(LedgerError::HashMismatch("payload"));
        }
        let record_id = Sha256::digest_serializable(&(
            LEDGER_SCHEMA_VERSION,
            &self.cache_key_sha256,
            &self.payload_sha256,
        ))?;
        if record_id != self.record_id {
            return Err(LedgerError::HashMismatch("record"));
        }
        let byte_len =
            crate::identity::canonical_json_bytes(&RecordSizeProjection::from(self))?.len() as u64;
        if byte_len != self.byte_len {
            return Err(LedgerError::RecordSizeMismatch);
        }
        Ok(())
    }
}

#[derive(Serialize)]
struct RecordSizeProjection<'a> {
    schema_version: &'a str,
    record_id: &'a Sha256,
    cache_key_sha256: &'a Sha256,
    project_sha256: &'a Sha256,
    index_signature: Signature64,
    kind: LedgerRecordKind,
    scope: CacheScope,
    subject_id: &'a str,
    origin_world_sha256: &'a Sha256,
    task_sha256: &'a Option<Sha256>,
    position_sha256: &'a Option<Sha256>,
    policy_sha256: &'a Sha256,
    producer_bindings: &'a ProducerBindings,
    evidence_epoch: Option<u64>,
    action_precondition_sha256: &'a Option<Sha256>,
    negative_query: &'a Option<NegativeQuery>,
    source_bindings: &'a [ExactBinding],
    dependency_bindings: &'a [ExactBinding],
    payload_sha256: &'a Sha256,
    payload: &'a LedgerPayload,
}

impl<'a> From<&'a LedgerRecord> for RecordSizeProjection<'a> {
    fn from(record: &'a LedgerRecord) -> Self {
        Self {
            schema_version: &record.schema_version,
            record_id: &record.record_id,
            cache_key_sha256: &record.cache_key_sha256,
            project_sha256: &record.project_sha256,
            index_signature: record.index_signature,
            kind: record.kind,
            scope: record.scope,
            subject_id: &record.subject_id,
            origin_world_sha256: &record.origin_world_sha256,
            task_sha256: &record.task_sha256,
            position_sha256: &record.position_sha256,
            policy_sha256: &record.policy_sha256,
            producer_bindings: &record.producer_bindings,
            evidence_epoch: record.evidence_epoch,
            action_precondition_sha256: &record.action_precondition_sha256,
            negative_query: &record.negative_query,
            source_bindings: &record.source_bindings,
            dependency_bindings: &record.dependency_bindings,
            payload_sha256: &record.payload_sha256,
            payload: &record.payload,
        }
    }
}

#[derive(Clone, Copy, Debug, Default, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct LedgerStats {
    pub hits: u64,
    pub misses: u64,
    pub collisions: u64,
    pub stale: u64,
    pub insertions: u64,
    pub invalidations: u64,
    pub evictions: u64,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum MissReason {
    EmptyBucket,
    SignatureCollision,
    StaleProvenance,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum ProbeOutcome {
    Hit(Box<LedgerRecord>),
    Miss(MissReason),
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct InsertOutcome {
    pub record_id: Sha256,
    pub retained: bool,
    pub evicted_record_ids: Vec<Sha256>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct LedgerSnapshot {
    pub schema_version: String,
    pub project_sha256: Sha256,
    pub config: LedgerConfig,
    pub records: Vec<LedgerRecord>,
}

/// Bounded deterministic cache. Logical sequences replace wall-clock LRU.
#[derive(Clone, Debug)]
pub struct Ledger {
    project_sha256: Sha256,
    config: LedgerConfig,
    records: BTreeMap<Sha256, LedgerRecord>,
    buckets: BTreeMap<Signature64, BTreeSet<Sha256>>,
    reverse_bindings: BTreeMap<String, BTreeSet<Sha256>>,
    pinned: BTreeSet<Sha256>,
    total_bytes: u64,
    logical_seq: u64,
    stats: LedgerStats,
}

impl Ledger {
    pub fn new(project_sha256: Sha256, config: LedgerConfig) -> Result<Self, LedgerError> {
        config.validate()?;
        Ok(Self {
            project_sha256,
            config,
            records: BTreeMap::new(),
            buckets: BTreeMap::new(),
            reverse_bindings: BTreeMap::new(),
            pinned: BTreeSet::new(),
            total_bytes: 0,
            logical_seq: 0,
            stats: LedgerStats::default(),
        })
    }

    pub fn from_snapshot(snapshot: LedgerSnapshot) -> Result<Self, LedgerError> {
        if snapshot.schema_version != LEDGER_SCHEMA_VERSION {
            return Err(LedgerError::UnsupportedSchema(snapshot.schema_version));
        }
        let mut ledger = Self::new(snapshot.project_sha256, snapshot.config)?;
        for record in snapshot.records {
            record.validate()?;
            if record.project_sha256 != ledger.project_sha256 {
                return Err(LedgerError::ProjectMismatch);
            }
            if ledger.records.contains_key(&record.cache_key_sha256) {
                return Err(LedgerError::DuplicateRecord);
            }
            ledger.logical_seq = ledger
                .logical_seq
                .max(record.inserted_seq)
                .max(record.last_access_seq);
            ledger.index_record(record);
        }
        if ledger.records.len() > ledger.config.max_records
            || ledger.total_bytes > ledger.config.max_bytes
        {
            return Err(LedgerError::SnapshotCapacity);
        }
        Ok(ledger)
    }

    #[must_use]
    pub fn snapshot(&self) -> LedgerSnapshot {
        LedgerSnapshot {
            schema_version: LEDGER_SCHEMA_VERSION.to_owned(),
            project_sha256: self.project_sha256.clone(),
            config: self.config,
            records: self.records.values().cloned().collect(),
        }
    }

    #[must_use]
    pub fn stats(&self) -> LedgerStats {
        self.stats
    }

    #[must_use]
    pub fn len(&self) -> usize {
        self.records.len()
    }

    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.records.is_empty()
    }

    #[must_use]
    pub fn total_bytes(&self) -> u64 {
        self.total_bytes
    }

    pub fn insert(&mut self, input: LedgerRecordInput) -> Result<InsertOutcome, LedgerError> {
        let mut record = LedgerRecord::from_input(input)?;
        if record.project_sha256 != self.project_sha256 {
            return Err(LedgerError::ProjectMismatch);
        }
        if record.byte_len > self.config.max_bytes {
            return Err(LedgerError::RecordTooLarge);
        }
        self.logical_seq = self.logical_seq.saturating_add(1);
        record.inserted_seq = self.logical_seq;
        record.last_access_seq = self.logical_seq;
        let record_id = record.record_id.clone();
        if self.records.contains_key(&record.cache_key_sha256) {
            self.remove_key(&record.cache_key_sha256);
        }
        let cache_key = record.cache_key_sha256.clone();
        self.index_record(record);
        self.stats.insertions = self.stats.insertions.saturating_add(1);
        let evicted_record_ids = self.evict_to_capacity();
        let retained = self.records.contains_key(&cache_key);
        Ok(InsertOutcome {
            record_id,
            retained,
            evicted_record_ids,
        })
    }

    pub fn probe(&mut self, lookup: &LedgerLookup) -> Result<ProbeOutcome, LedgerError> {
        lookup.validate()?;
        if lookup.project_sha256 != self.project_sha256 {
            return Err(LedgerError::ProjectMismatch);
        }
        let expected_key = lookup.cache_key_sha256()?;
        let Some(bucket) = self.buckets.get(&lookup.index_signature) else {
            self.stats.misses = self.stats.misses.saturating_add(1);
            return Ok(ProbeOutcome::Miss(MissReason::EmptyBucket));
        };
        if bucket.contains(&expected_key) {
            self.logical_seq = self.logical_seq.saturating_add(1);
            let record = self
                .records
                .get_mut(&expected_key)
                .ok_or(LedgerError::CorruptIndex)?;
            record.validate()?;
            if record.scope != CacheScope::Source
                && record.origin_world_sha256 != lookup.world_sha256
            {
                return Err(LedgerError::CorruptIndex);
            }
            record.last_access_seq = self.logical_seq;
            self.stats.hits = self.stats.hits.saturating_add(1);
            return Ok(ProbeOutcome::Hit(Box::new(record.clone())));
        }
        let stale = bucket.iter().any(|key| {
            self.records.get(key).is_some_and(|record| {
                record.kind == lookup.kind && record.subject_id == lookup.subject_id
            })
        });
        self.stats.misses = self.stats.misses.saturating_add(1);
        if stale {
            self.stats.stale = self.stats.stale.saturating_add(1);
            Ok(ProbeOutcome::Miss(MissReason::StaleProvenance))
        } else {
            self.stats.collisions = self.stats.collisions.saturating_add(1);
            Ok(ProbeOutcome::Miss(MissReason::SignatureCollision))
        }
    }

    pub fn pin(&mut self, cache_key_sha256: &Sha256) -> Result<(), LedgerError> {
        if !self.records.contains_key(cache_key_sha256) {
            return Err(LedgerError::MissingRecord);
        }
        self.pinned.insert(cache_key_sha256.clone());
        Ok(())
    }

    pub fn unpin(&mut self, cache_key_sha256: &Sha256) {
        self.pinned.remove(cache_key_sha256);
    }

    /// Invalidate records whose exact source/dependency binding changed.
    pub fn invalidate_binding(
        &mut self,
        binding_id: &str,
        current_content_sha256: &Sha256,
    ) -> Result<Vec<Sha256>, LedgerError> {
        validate_stable_text("binding_id", binding_id)?;
        let keys = self
            .reverse_bindings
            .get(binding_id)
            .cloned()
            .unwrap_or_default();
        let mut invalidated = Vec::new();
        for key in keys {
            let changed = self.records.get(&key).is_some_and(|record| {
                record
                    .source_bindings
                    .iter()
                    .chain(record.dependency_bindings.iter())
                    .any(|binding| {
                        binding.binding_id == binding_id
                            && &binding.content_sha256 != current_content_sha256
                    })
            });
            if changed && let Some(record) = self.remove_key(&key) {
                invalidated.push(record.record_id);
            }
        }
        invalidated.sort();
        self.stats.invalidations = self
            .stats
            .invalidations
            .saturating_add(invalidated.len() as u64);
        Ok(invalidated)
    }

    pub fn invalidate_policy(&mut self, policy_sha256: &Sha256) -> Vec<Sha256> {
        let keys = self
            .records
            .iter()
            .filter(|(_, record)| &record.policy_sha256 != policy_sha256)
            .map(|(key, _)| key.clone())
            .collect::<Vec<_>>();
        let mut invalidated = keys
            .into_iter()
            .filter_map(|key| self.remove_key(&key).map(|record| record.record_id))
            .collect::<Vec<_>>();
        invalidated.sort();
        self.stats.invalidations = self
            .stats
            .invalidations
            .saturating_add(invalidated.len() as u64);
        invalidated
    }

    fn index_record(&mut self, record: LedgerRecord) {
        let key = record.cache_key_sha256.clone();
        self.total_bytes = self.total_bytes.saturating_add(record.byte_len);
        self.buckets
            .entry(record.index_signature)
            .or_default()
            .insert(key.clone());
        for binding in record
            .source_bindings
            .iter()
            .chain(record.dependency_bindings.iter())
        {
            self.reverse_bindings
                .entry(binding.binding_id.clone())
                .or_default()
                .insert(key.clone());
        }
        self.records.insert(key, record);
    }

    fn remove_key(&mut self, key: &Sha256) -> Option<LedgerRecord> {
        let record = self.records.remove(key)?;
        self.total_bytes = self.total_bytes.saturating_sub(record.byte_len);
        if let Some(bucket) = self.buckets.get_mut(&record.index_signature) {
            bucket.remove(key);
            if bucket.is_empty() {
                self.buckets.remove(&record.index_signature);
            }
        }
        for binding in record
            .source_bindings
            .iter()
            .chain(record.dependency_bindings.iter())
        {
            if let Some(keys) = self.reverse_bindings.get_mut(&binding.binding_id) {
                keys.remove(key);
                if keys.is_empty() {
                    self.reverse_bindings.remove(&binding.binding_id);
                }
            }
        }
        self.pinned.remove(key);
        Some(record)
    }

    fn evict_to_capacity(&mut self) -> Vec<Sha256> {
        let mut evicted = Vec::new();
        while self.records.len() > self.config.max_records
            || self.total_bytes > self.config.max_bytes
        {
            let candidate = self
                .records
                .iter()
                .filter(|(key, _)| !self.pinned.contains(*key))
                .min_by(|(left_key, left), (right_key, right)| {
                    (left.last_access_seq, &left.record_id, *left_key).cmp(&(
                        right.last_access_seq,
                        &right.record_id,
                        *right_key,
                    ))
                })
                .map(|(key, _)| key.clone());
            let Some(key) = candidate else {
                break;
            };
            if let Some(record) = self.remove_key(&key) {
                evicted.push(record.record_id);
                self.stats.evictions = self.stats.evictions.saturating_add(1);
            }
        }
        evicted
    }
}

fn validate_bindings(bindings: &[ExactBinding], name: &'static str) -> Result<(), LedgerError> {
    if bindings.len() > 4_096
        || !bindings
            .windows(2)
            .all(|pair| pair[0].binding_id < pair[1].binding_id)
    {
        return Err(LedgerError::NonCanonical(name));
    }
    for binding in bindings {
        validate_stable_text("binding_id", &binding.binding_id)?;
    }
    Ok(())
}

/// A reusable negative result is authoritative only for the exact source set
/// whose hashes are carried by the lookup and revalidated on every probe.
fn negative_sources_match(inspected_source_ids: &[String], bindings: &[ExactBinding]) -> bool {
    inspected_source_ids.len() == bindings.len()
        && inspected_source_ids
            .iter()
            .zip(bindings)
            .all(|(source_id, binding)| source_id == &binding.binding_id)
}

fn validate_producers(producers: &ProducerBindings) -> Result<(), LedgerError> {
    if producers.schema_version != "contextfish.producers.v1"
        || producers.producers.is_empty()
        || producers.producers.len() > 64
    {
        return Err(LedgerError::InvalidProducers);
    }
    for (name, version) in &producers.producers {
        validate_stable_text("producer name", name)?;
        validate_stable_text("producer version", version)?;
    }
    Ok(())
}

fn validate_stable_text(name: &'static str, value: &str) -> Result<(), LedgerError> {
    if value.is_empty()
        || value.len() > 128
        || !value.is_ascii()
        || value.starts_with('/')
        || value.contains('\\')
        || value.contains("../")
        || value.chars().any(char::is_control)
    {
        return Err(LedgerError::InvalidField(name));
    }
    Ok(())
}

#[derive(Debug)]
pub enum LedgerError {
    InvalidConfig,
    UnsupportedSchema(String),
    InvalidField(&'static str),
    InvalidProducers,
    InvalidScope,
    DuplicateBinding,
    DuplicateRecord,
    NonCanonical(&'static str),
    PayloadKindMismatch,
    InvalidNegativeRecord,
    ProjectMismatch,
    HashMismatch(&'static str),
    RecordSizeMismatch,
    RecordTooLarge,
    SnapshotCapacity,
    CorruptIndex,
    MissingRecord,
    Identity(IdentityError),
}

impl fmt::Display for LedgerError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidConfig => formatter.write_str("invalid ledger capacity"),
            Self::UnsupportedSchema(schema) => write!(formatter, "unsupported schema {schema}"),
            Self::InvalidField(field) => write!(formatter, "invalid sanitized field {field}"),
            Self::InvalidProducers => formatter.write_str("invalid producer bindings"),
            Self::InvalidScope => formatter.write_str("ledger scope fields are inconsistent"),
            Self::DuplicateBinding => formatter.write_str("duplicate exact binding"),
            Self::DuplicateRecord => formatter.write_str("duplicate ledger cache key"),
            Self::NonCanonical(field) => write!(formatter, "non-canonical {field}"),
            Self::PayloadKindMismatch => formatter.write_str("payload kind does not match record"),
            Self::InvalidNegativeRecord => formatter.write_str(
                "negative cache record must bind one exact query scope and bounded effort",
            ),
            Self::ProjectMismatch => formatter.write_str("record belongs to a different project"),
            Self::HashMismatch(field) => write!(formatter, "exact hash mismatch for {field}"),
            Self::RecordSizeMismatch => formatter.write_str("ledger record byte length mismatch"),
            Self::RecordTooLarge => formatter.write_str("ledger record exceeds byte capacity"),
            Self::SnapshotCapacity => formatter.write_str("ledger snapshot exceeds capacity"),
            Self::CorruptIndex => formatter.write_str("ledger index is inconsistent"),
            Self::MissingRecord => formatter.write_str("ledger record does not exist"),
            Self::Identity(error) => write!(formatter, "identity error: {error}"),
        }
    }
}

impl std::error::Error for LedgerError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Identity(error) => Some(error),
            _ => None,
        }
    }
}

impl From<IdentityError> for LedgerError {
    fn from(error: IdentityError) -> Self {
        Self::Identity(error)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hash(label: &str) -> Sha256 {
        Sha256::digest_bytes(label.as_bytes())
    }

    fn binding(id: &str, content: &str) -> ExactBinding {
        ExactBinding {
            binding_id: id.to_owned(),
            content_sha256: hash(content),
            metadata_sha256: hash("metadata"),
        }
    }

    fn candidate_payload(id: &str) -> LedgerPayload {
        LedgerPayload::Candidate {
            candidate_id: CandidateId::new(id).expect("test candidate ID is valid"),
            piece_id: PieceId::new(id).expect("test piece ID is valid"),
            evidence_id: EvidenceId::new(id).expect("test evidence ID is valid"),
            descriptor_sha256: hash(id),
            action_ids: vec![ActionId::new(id).expect("test action ID is valid")],
        }
    }

    fn source_lookup(project: &Sha256, subject: &str, world: &str) -> LedgerLookup {
        LedgerLookup::source_scoped(
            project.clone(),
            LedgerRecordKind::Candidate,
            subject.to_owned(),
            hash(world),
            hash("policy"),
            vec![binding("source:one", "blob:v1")],
        )
    }

    fn negative_lookup(project: &Sha256, effort_limit: u64) -> LedgerLookup {
        let mut lookup = LedgerLookup::source_scoped(
            project.clone(),
            LedgerRecordKind::Negative,
            "negative:query".to_owned(),
            hash("world"),
            hash("policy"),
            vec![binding("source:one", "blob:v1")],
        );
        lookup.negative_query = Some(NegativeQuery {
            query_scope_sha256: hash("query scope"),
            effort_limit,
        });
        lookup
    }

    fn negative_payload(effort_limit: u64) -> LedgerPayload {
        LedgerPayload::Negative {
            query_scope_sha256: hash("query scope"),
            inspected_source_ids: vec!["source:one".to_owned()],
            inspected_count: 1,
            effort_limit,
            result: NegativeResult::NotFoundUnderScope,
        }
    }

    #[test]
    fn exact_source_binding_can_cross_unrelated_world_change() {
        let project = hash("project");
        let mut ledger =
            Ledger::new(project.clone(), LedgerConfig::default()).expect("config is valid");
        let lookup = source_lookup(&project, "candidate:one", "world:one");
        ledger
            .insert(LedgerRecordInput {
                lookup: lookup.clone(),
                payload: candidate_payload("candidate.one"),
            })
            .expect("record inserts");
        let mut later_world = lookup;
        later_world.world_sha256 = hash("world:two");
        assert!(matches!(
            ledger.probe(&later_world).expect("probe is valid"),
            ProbeOutcome::Hit(_)
        ));
    }

    #[test]
    fn source_scope_without_an_exact_binding_is_rejected() {
        let project = hash("project");
        let lookup = LedgerLookup::source_scoped(
            project.clone(),
            LedgerRecordKind::Candidate,
            "candidate:unbound".to_owned(),
            hash("world"),
            hash("policy"),
            Vec::new(),
        );
        assert!(matches!(lookup.validate(), Err(LedgerError::InvalidScope)));
        let mut ledger = Ledger::new(project, LedgerConfig::default()).expect("config is valid");
        assert!(matches!(
            ledger.probe(&lookup),
            Err(LedgerError::InvalidScope)
        ));
    }

    #[test]
    fn changed_dependency_is_stale_and_never_a_hit() {
        let project = hash("project");
        let mut ledger =
            Ledger::new(project.clone(), LedgerConfig::default()).expect("config is valid");
        let lookup = source_lookup(&project, "candidate:one", "world:one");
        ledger
            .insert(LedgerRecordInput {
                lookup: lookup.clone(),
                payload: candidate_payload("candidate.one"),
            })
            .expect("record inserts");
        let mut changed = lookup;
        changed.source_bindings = vec![binding("source:one", "blob:v2")];
        assert_eq!(
            ledger.probe(&changed).expect("probe is valid"),
            ProbeOutcome::Miss(MissReason::StaleProvenance)
        );
        assert_eq!(
            ledger
                .invalidate_binding("source:one", &hash("blob:v2"))
                .expect("binding is valid")
                .len(),
            1
        );
        assert!(ledger.is_empty());
    }

    #[test]
    fn equal_signature_with_different_sha_is_counted_collision() {
        let project = hash("project");
        let mut ledger =
            Ledger::new(project.clone(), LedgerConfig::default()).expect("config is valid");
        let mut stored = source_lookup(&project, "candidate:one", "world");
        stored.index_signature = Signature64::new(7);
        ledger
            .insert(LedgerRecordInput {
                lookup: stored,
                payload: candidate_payload("candidate.one"),
            })
            .expect("record inserts");
        let mut collision = source_lookup(&project, "candidate:two", "world");
        collision.index_signature = Signature64::new(7);
        assert_eq!(
            ledger.probe(&collision).expect("probe is valid"),
            ProbeOutcome::Miss(MissReason::SignatureCollision)
        );
        assert_eq!(ledger.stats().collisions, 1);
    }

    #[test]
    fn logical_lru_evicts_deterministically() {
        let project = hash("project");
        let config = LedgerConfig {
            max_records: 1,
            max_bytes: 1_048_576,
        };
        let mut ledger = Ledger::new(project.clone(), config).expect("config is valid");
        for suffix in ["one", "two"] {
            ledger
                .insert(LedgerRecordInput {
                    lookup: source_lookup(&project, &format!("candidate:{suffix}"), "world"),
                    payload: candidate_payload(&format!("candidate.{suffix}")),
                })
                .expect("record inserts");
        }
        assert_eq!(ledger.len(), 1);
        assert_eq!(ledger.stats().evictions, 1);
    }

    #[test]
    fn negative_result_is_bound_to_query_scope_and_effort() {
        let project = hash("project");
        let mut ledger =
            Ledger::new(project.clone(), LedgerConfig::default()).expect("config is valid");
        let lookup = negative_lookup(&project, 4);
        ledger
            .insert(LedgerRecordInput {
                lookup: lookup.clone(),
                payload: negative_payload(4),
            })
            .expect("bounded negative inserts");

        let mut changed_effort = lookup.clone();
        changed_effort
            .negative_query
            .as_mut()
            .expect("negative query exists")
            .effort_limit = 5;
        assert_eq!(
            ledger.probe(&changed_effort).expect("probe is valid"),
            ProbeOutcome::Miss(MissReason::StaleProvenance)
        );

        let mut changed_scope = lookup;
        changed_scope
            .negative_query
            .as_mut()
            .expect("negative query exists")
            .query_scope_sha256 = hash("other scope");
        assert_eq!(
            ledger.probe(&changed_scope).expect("probe is valid"),
            ProbeOutcome::Miss(MissReason::StaleProvenance)
        );
        assert_eq!(
            ledger
                .invalidate_binding("source:one", &hash("blob:v2"))
                .expect("binding is valid")
                .len(),
            1
        );
    }

    #[test]
    fn negative_result_rejects_unbound_inspected_sources() {
        let project = hash("project");
        let mut ledger =
            Ledger::new(project.clone(), LedgerConfig::default()).expect("config is valid");
        let lookup = negative_lookup(&project, 4);
        let mut payload = negative_payload(4);
        let LedgerPayload::Negative {
            inspected_source_ids,
            ..
        } = &mut payload
        else {
            unreachable!("fixture is a negative payload");
        };
        inspected_source_ids[0] = "source:unbound".to_owned();

        let error = ledger
            .insert(LedgerRecordInput { lookup, payload })
            .expect_err("an inspected source without an exact hash binding is unsafe");
        assert!(matches!(error, LedgerError::InvalidNegativeRecord));
    }

    #[test]
    fn policy_and_producer_mismatch_are_stale_misses() {
        let project = hash("project");
        let mut ledger =
            Ledger::new(project.clone(), LedgerConfig::default()).expect("config is valid");
        let lookup = source_lookup(&project, "candidate:one", "world");
        ledger
            .insert(LedgerRecordInput {
                lookup: lookup.clone(),
                payload: candidate_payload("candidate.one"),
            })
            .expect("record inserts");

        let mut changed_policy = lookup.clone();
        changed_policy.policy_sha256 = hash("other policy");
        assert_eq!(
            ledger.probe(&changed_policy).expect("probe is valid"),
            ProbeOutcome::Miss(MissReason::StaleProvenance)
        );

        let mut changed_producer = lookup;
        changed_producer
            .producer_bindings
            .producers
            .insert("contextfish".to_owned(), "other-version".to_owned());
        assert_eq!(
            ledger.probe(&changed_producer).expect("probe is valid"),
            ProbeOutcome::Miss(MissReason::StaleProvenance)
        );
    }

    #[test]
    fn pinned_capacity_never_exceeds_config() {
        let project = hash("project");
        let config = LedgerConfig {
            max_records: 1,
            max_bytes: 1_048_576,
        };
        let mut ledger = Ledger::new(project.clone(), config).expect("config is valid");
        let first_lookup = source_lookup(&project, "candidate:one", "world");
        let first_key = first_lookup.cache_key_sha256().expect("lookup hashes");
        ledger
            .insert(LedgerRecordInput {
                lookup: first_lookup,
                payload: candidate_payload("candidate.one"),
            })
            .expect("first record inserts");
        ledger.pin(&first_key).expect("record pins");
        let outcome = ledger
            .insert(LedgerRecordInput {
                lookup: source_lookup(&project, "candidate:two", "world"),
                payload: candidate_payload("candidate.two"),
            })
            .expect("second insert is handled");
        assert!(!outcome.retained);
        assert_eq!(ledger.len(), 1);
        assert!(ledger.total_bytes() <= config.max_bytes);
    }

    #[test]
    fn corrupt_snapshot_payload_hash_is_rejected() {
        let project = hash("project");
        let mut ledger = Ledger::new(project, LedgerConfig::default()).expect("config is valid");
        let lookup = source_lookup(&ledger.project_sha256, "candidate:one", "world");
        ledger
            .insert(LedgerRecordInput {
                lookup,
                payload: candidate_payload("candidate.one"),
            })
            .expect("record inserts");
        let mut snapshot = ledger.snapshot();
        snapshot.records[0].payload_sha256 = hash("forged");
        assert!(matches!(
            Ledger::from_snapshot(snapshot),
            Err(LedgerError::HashMismatch("payload"))
        ));
    }

    #[test]
    fn snapshot_enforces_project_isolation() {
        let project = hash("project");
        let mut ledger =
            Ledger::new(project.clone(), LedgerConfig::default()).expect("config is valid");
        ledger
            .insert(LedgerRecordInput {
                lookup: source_lookup(&project, "candidate:one", "world"),
                payload: candidate_payload("candidate.one"),
            })
            .expect("record inserts");
        let mut snapshot = ledger.snapshot();
        snapshot.project_sha256 = hash("other project");
        assert!(matches!(
            Ledger::from_snapshot(snapshot),
            Err(LedgerError::ProjectMismatch)
        ));
    }

    #[test]
    fn torn_snapshot_authoritative_fields_are_rejected() {
        let project = hash("project");
        let mut ledger =
            Ledger::new(project.clone(), LedgerConfig::default()).expect("config is valid");
        ledger
            .insert(LedgerRecordInput {
                lookup: source_lookup(&project, "candidate:one", "world"),
                payload: candidate_payload("candidate.one"),
            })
            .expect("record inserts");
        for field in ["cache", "record", "size"] {
            let mut snapshot = ledger.snapshot();
            match field {
                "cache" => snapshot.records[0].cache_key_sha256 = hash("torn cache"),
                "record" => snapshot.records[0].record_id = hash("torn record"),
                "size" => snapshot.records[0].byte_len += 1,
                _ => unreachable!("fixed test fields"),
            }
            assert!(
                Ledger::from_snapshot(snapshot).is_err(),
                "accepted torn {field}"
            );
        }
    }
}
