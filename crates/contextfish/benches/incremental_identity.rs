use std::hint::black_box;
use std::time::{Duration, Instant};

use contextfish::board::{Board, BoardTransition, Lane, Maturity, Square};
use contextfish::eval::EvalFeatures;
use contextfish::identity::Sha256;
use contextfish::model::{
    ActionId, ArgumentRole, AuthorityLevel, BudgetState, EngineVersions, EvidenceId,
    MandatoryClass, Observation, ObservationId, Piece, PieceId, PieceRole, Position, PositionSeed,
    TrustLevel,
};

const ENTRIES: usize = 2_048;
const ITERATIONS: u32 = 100;

fn digest(byte: u8) -> Sha256 {
    Sha256::from_hex(format!("{byte:02x}").repeat(32)).expect("benchmark digest")
}

fn fixture() -> Position {
    let piece_id = PieceId::new("owner-goal").expect("benchmark ID");
    let square = Square::new(Lane::A, Maturity::LOCKED);
    let owner = Piece {
        piece_id: piece_id.clone(),
        evidence_id: EvidenceId::new("owner-evidence").expect("benchmark ID"),
        source_sha256: digest(1),
        square,
        role: PieceRole::King,
        side: ArgumentRole::Builder,
        mandatory: Some(MandatoryClass::OwnerAuthority),
        authority: AuthorityLevel::Owner,
        trust: TrustLevel::Trusted,
        estimated_bytes: 1,
        estimated_tokens: 1,
        forcing_ids: Default::default(),
        eval_features: EvalFeatures::default(),
    };
    let board = Board::empty()
        .transition(&BoardTransition::Admit {
            piece_id: piece_id.as_str().to_owned(),
            to: square,
        })
        .expect("benchmark board")
        .0;
    let mut position = Position::from_compiler(PositionSeed {
        world_sha256: digest(2),
        policy_sha256: digest(3),
        board,
        pieces: vec![owner],
        displaced: Vec::new(),
        candidates: Vec::new(),
        hypotheses: Vec::new(),
        forcing_items: Vec::new(),
        observations: Vec::new(),
        actions: Vec::new(),
        side_to_move: ArgumentRole::Builder,
        evidence_epoch: 0,
        budgets: BudgetState::default(),
        versions: EngineVersions::default(),
    })
    .expect("benchmark position");
    for index in 0..ENTRIES {
        let observation_id =
            ObservationId::new(format!("observation-{index:04}")).expect("benchmark ID");
        position.observations.insert(
            observation_id.clone(),
            Observation {
                observation_id,
                action_id: ActionId::new(format!("historical-action-{index:04}"))
                    .expect("benchmark ID"),
                outcome_sha256: digest(u8::try_from(index % 251 + 1).expect("bounded byte")),
                evidence_epoch: 0,
            },
        );
    }
    position.refresh_identities().expect("benchmark identities");
    position.validate().expect("benchmark position validates");
    position
}

fn measure(mut operation: impl FnMut()) -> Duration {
    let started = Instant::now();
    for _ in 0..ITERATIONS {
        operation();
    }
    started.elapsed()
}

fn nanos_per_iteration(duration: Duration) -> u128 {
    duration.as_nanos() / u128::from(ITERATIONS)
}

fn main() {
    let baseline = fixture();
    let mut changed = baseline.clone();
    changed
        .observations
        .get_mut(&ObservationId::new("observation-2047").expect("benchmark ID"))
        .expect("last observation")
        .outcome_sha256 = digest(252);

    let mut advisory = changed.clone();
    advisory
        .refresh_advisory_signature_from(&baseline)
        .expect("incremental advisory signature");
    assert_eq!(
        advisory.signature,
        changed
            .recomputed_signature()
            .expect("full advisory signature")
    );

    let mut incremental_advisory = changed.clone();
    let advisory_delta = measure(|| {
        incremental_advisory.signature = baseline.signature;
        incremental_advisory
            .refresh_advisory_signature_from(black_box(&baseline))
            .expect("incremental advisory signature");
        black_box(incremental_advisory.signature);
    });
    let full_advisory = measure(|| {
        black_box(
            changed
                .recomputed_signature()
                .expect("full advisory signature"),
        );
    });

    let mut incremental_exact = changed.clone();
    let incremental_end_to_end = measure(|| {
        incremental_exact.signature = baseline.signature;
        incremental_exact
            .refresh_incremental_from(black_box(&baseline))
            .expect("incremental identities");
        black_box(&incremental_exact.position_sha256);
    });
    let mut full_exact = changed;
    let full_end_to_end = measure(|| {
        full_exact.refresh_identities().expect("full identities");
        black_box(&full_exact.position_sha256);
    });

    println!("contextfish incremental identity diagnostic");
    println!("entries={ENTRIES} iterations={ITERATIONS}");
    println!(
        "advisory_delta_ns_per_iter={}",
        nanos_per_iteration(advisory_delta)
    );
    println!(
        "advisory_full_ns_per_iter={}",
        nanos_per_iteration(full_advisory)
    );
    println!(
        "end_to_end_incremental_ns_per_iter={}",
        nanos_per_iteration(incremental_end_to_end)
    );
    println!(
        "end_to_end_full_ns_per_iter={}",
        nanos_per_iteration(full_end_to_end)
    );
}
