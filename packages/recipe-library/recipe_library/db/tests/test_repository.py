"""Contract tests for canonical projections, indexed queries, and audit writes."""

from __future__ import annotations

import concurrent.futures
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from recipe_library.admission import AdmissionDecision, RecipeFeatureConfig
from recipe_library.db import (
    DatabaseIntegrityError,
    SQLiteRecipeRepository,
)
from recipe_library.fixtures import hand_authored_fixtures
from recipe_library.hashing import canonical_json_bytes, model_sha256, sha256_bytes
from recipe_library.proofs import MeasuredArtifactBundle, build_claim
from recipe_library.retrieval import RecipeQuery, RecipeRetriever
from recipe_library.schema import RecipeRecord


def _measured_bundle(record: RecipeRecord) -> tuple[object, MeasuredArtifactBundle]:
    generation_id = "gen-db-test-001"
    geometry = b"ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n"
    geometry_sha256 = sha256_bytes(geometry)
    inputs = canonical_json_bytes(
        {"height_mm": 10.0, "length_mm": 20.0, "width_mm": 30.0}
    )
    facts = canonical_json_bytes(
        {
            "geometry_sha256": geometry_sha256,
            "is_valid": True,
            "solid_count": 1,
            "volume_mm3": 6_000.0,
        }
    )
    script = record.source.text.encode("utf-8")
    report = {
        "contract_version": "lattice.cad-verification/2",
        "status": "pass",
        "iteration": 1,
        "max_iterations": 1,
        "required_feature_ids": ["whole_artifact"],
        "required_check_ids": ["radial_blade_pattern"],
        "rendered_views": [
            {
                "view_id": view_id,
                "media_type": "image/png",
                "sha256": sha256_bytes(view_id.encode("ascii")),
                "byte_count": 1,
            }
            for view_id in ("iso", "front", "back", "left", "right", "top", "bottom")
        ],
        "feature_inspections": [
            {"feature_id": "whole_artifact", "status": "pass", "note": "visible"}
        ],
        "measured_checks": [
            {
                "check_id": "radial_blade_pattern",
                "tool_id": "radial_blade_pattern",
                "status": "verified_correct",
                "expected": {"blade_count": 3},
                "actual": {"blade_count": 3},
                "method": "test-kernel-measurement",
                "message": "",
                "failure_location_mm": None,
            }
        ],
        "missing_or_failed": [],
        "model_usage": [
            {
                "provider": "test",
                "model_id": "test-vision",
                "purpose": "vision_inspection",
                "input_tokens": 1,
                "output_tokens": 1,
                "input_usd_per_mtok": 0.0,
                "output_usd_per_mtok": 0.0,
                "usd": 0.0,
            }
        ],
        "total_cost_usd": 0.0,
    }
    evidence = canonical_json_bytes(
        {
            "brief": "Create a part with 3 radial blades.",
            "exact_inputs_sha256": sha256_bytes(inputs),
            "facts_sha256": sha256_bytes(facts),
            "generation_id": generation_id,
            "geometry_sha256": geometry_sha256,
            "license_sha256": model_sha256(record.license),
            "proof_contract_version": "lattice.recipe-measured-proof/2",
            "provenance_sha256": model_sha256(record.provenance),
            "recipe_source_sha256": record.source.sha256,
            "requires_geometry_evidence": True,
            "script_sha256": sha256_bytes(script),
            "verdict": "verified_correct",
            "verification_report": report,
        }
    )
    unsealed = MeasuredArtifactBundle(
        generation_manifest=b"{}",
        exact_inputs=inputs,
        script=script,
        facts=facts,
        geometry=geometry,
        evidence=evidence,
    )
    return build_claim(
        recipe=record,
        validation_id="val-db-test-001",
        source_generation_id=generation_id,
        measured_at_utc="2026-07-14T00:00:00Z",
        bundle_without_manifest=unsealed,
    )


class RepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary_directory = tempfile.TemporaryDirectory()
        self.repository = SQLiteRecipeRepository(
            f"{self._temporary_directory.name}/recipes.sqlite3",
            max_connections=8,
        )

    def tearDown(self) -> None:
        self.repository.close()
        self._temporary_directory.cleanup()

    def test_quarantine_rejection_round_trip_and_audit_events(self) -> None:
        record = hand_authored_fixtures()[0]
        self.repository.put_quarantined(record)
        self.assertEqual(self.repository.get(record.recipe_id), record)
        self.assertEqual(self.repository.statistics(record.recipe_id).attempt_count, 0)

        rejected = self.repository.record_rejection(
            record.recipe_id,
            AdmissionDecision(
                admitted=False,
                reasons=("license_rejected",),
                containment_backend="test",
            ),
        )
        self.assertEqual(rejected.admission_status, "rejected")
        self.assertEqual(rejected.rejection_reasons, ("license_rejected",))
        self.assertEqual(
            tuple(event.event_type for event in self.repository.events()),
            ("rejected", "inserted"),
        )

    def test_measured_admission_updates_stats_and_uses_indexed_retrieval(self) -> None:
        record = hand_authored_fixtures()[0]
        self.repository.put_quarantined(record)
        claim, bundle = _measured_bundle(record)
        admitted = self.repository.persist_measured_pass(
            record.recipe_id,
            decision=AdmissionDecision(
                admitted=True,
                reasons=(),
                containment_backend="test",
            ),
            claim=claim,
            bundle=bundle,
        )
        self.assertEqual(admitted.admission_status, "admitted")
        self.assertEqual(len(admitted.validation_history), 1)

        stats = self.repository.record_validation_failure(
            record.recipe_id, "geometry_regression"
        )
        self.assertEqual((stats.pass_count, stats.attempt_count, stats.pass_rate), (1, 2, 0.5))

        result = RecipeRetriever(
            self.repository,
            feature=RecipeFeatureConfig(enabled=True),
        ).retrieve(
            RecipeQuery(
                part_family="enclosure",
                required_features=("rectangular_prism",),
                parameters={
                    "height_mm": 10.0,
                    "length_mm": 20.0,
                    "width_mm": 30.0,
                },
            )
        )
        self.assertFalse(result.feature_disabled)
        self.assertEqual(tuple(item.recipe_id for item in result.candidates), (record.recipe_id,))
        report = self.repository.validate()
        self.assertTrue(report["ok"])
        self.assertEqual(report["record_count"], 1)
        self.assertEqual(report["event_count"], 3)
        self.assertEqual(report["fully_verified_event_count"], 3)
        self.assertEqual(report["retained_pre_cutover_event_count"], 0)
        self.assertEqual(report["cutover_count"], 0)
        self.assertEqual(report["event_log"], "ok")

    def test_validate_reads_projections_and_audit_from_one_snapshot(self) -> None:
        record = hand_authored_fixtures()[0]
        self.repository.put_quarantined(record)
        projection_read = threading.Event()
        write_finished = threading.Event()
        original_record_from_row = self.repository._record_from_row
        validator_thread_id = threading.get_ident()

        def write_after_projection() -> None:
            if not projection_read.wait(timeout=5.0):
                raise AssertionError("validate did not read the record projection")
            self.repository.record_validation_failure(record.recipe_id, "snapshot_race")
            write_finished.set()

        def pause_after_projection(
            connection: sqlite3.Connection, row: sqlite3.Row
        ) -> RecipeRecord:
            projected = original_record_from_row(connection, row)
            if threading.get_ident() != validator_thread_id:
                return projected
            projection_read.set()
            if not write_finished.wait(timeout=5.0):
                raise AssertionError("concurrent audit write did not finish")
            return projected

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            writer = executor.submit(write_after_projection)
            with mock.patch.object(
                self.repository,
                "_record_from_row",
                side_effect=pause_after_projection,
            ):
                report = self.repository.validate()
            writer.result(timeout=5.0)

        self.assertEqual(report["record_count"], 1)
        self.assertEqual(report["event_count"], 1)
        self.assertEqual(self.repository.verify_event_log(), 2)

    def test_projection_tampering_fails_soft(self) -> None:
        record = hand_authored_fixtures()[0]
        self.repository.put_quarantined(record)
        with self.repository.connection_pool.transaction(write=True) as connection:
            connection.execute(
                """
                UPDATE recipe_compatibility_tags
                SET tag = 'tampered'
                WHERE recipe_id = ? AND tag_kind = 'feature'
                """,
                (record.recipe_id,),
            )
        with self.assertRaises(DatabaseIntegrityError):
            self.repository.get(record.recipe_id)

    def test_audit_hash_tampering_is_detected_against_current_record(self) -> None:
        record = hand_authored_fixtures()[0]
        self.repository.put_quarantined(record)
        self.assertEqual(self.repository.verify_event_log(), 1)
        with self.repository.connection_pool.transaction(write=True) as connection:
            connection.execute(
                """
                UPDATE recipe_events
                SET record_sha256 = ?
                WHERE recipe_id = ?
                """,
                ("0" * 64, record.recipe_id),
            )
        with self.assertRaises(DatabaseIntegrityError):
            self.repository.verify_event_log()

    def test_event_details_require_an_exact_object_schema(self) -> None:
        record = hand_authored_fixtures()[0]
        self.repository.put_quarantined(record)
        invalid_details = (
            canonical_json_bytes([]),
            canonical_json_bytes({"unexpected": True}),
        )
        for details_json in invalid_details:
            with self.subTest(details_json=details_json):
                with self.repository.connection_pool.transaction(
                    write=True
                ) as connection:
                    connection.execute(
                        """
                        UPDATE recipe_events
                        SET details_json = ?
                        WHERE recipe_id = ?
                        """,
                        (details_json, record.recipe_id),
                    )
                with self.assertRaises(DatabaseIntegrityError):
                    self.repository.events(recipe_id=record.recipe_id)
                with self.assertRaises(DatabaseIntegrityError):
                    self.repository.verify_event_log()

    def test_event_timestamp_must_be_a_real_canonical_utc_second(self) -> None:
        record = hand_authored_fixtures()[0]
        self.repository.put_quarantined(record)
        with self.assertRaises(DatabaseIntegrityError):
            with self.repository.connection_pool.transaction(write=True) as connection:
                connection.execute(
                    """
                    UPDATE recipe_events
                    SET occurred_at_utc = '2026-99-99T99:99:99Z'
                    WHERE recipe_id = ?
                    """,
                    (record.recipe_id,),
                )
        self.assertEqual(self.repository.verify_event_log(), 1)

    def test_failed_event_count_must_reconcile_with_statistics(self) -> None:
        record = hand_authored_fixtures()[0]
        self.repository.put_quarantined(record)
        self.repository.record_validation_failure(record.recipe_id, "test_failure")
        with self.repository.connection_pool.transaction(write=True) as connection:
            connection.execute(
                """
                DELETE FROM recipe_events
                WHERE recipe_id = ? AND event_type = 'validation_failed'
                """,
                (record.recipe_id,),
            )
        with self.assertRaises(DatabaseIntegrityError):
            self.repository.verify_event_log()

    def test_pass_count_must_reconcile_with_canonical_validations(self) -> None:
        record = hand_authored_fixtures()[0]
        self.repository.put_quarantined(record)
        with self.repository.connection_pool.transaction(write=True) as connection:
            connection.execute(
                """
                UPDATE recipe_stats
                SET pass_count = 1,
                    attempt_count = 1,
                    pass_rate = 1.0,
                    last_pass_at_utc = '2026-07-14T00:00:00Z'
                WHERE recipe_id = ?
                """,
                (record.recipe_id,),
            )
        with self.assertRaises(DatabaseIntegrityError):
            self.repository.verify_event_log()

    def test_concurrent_validation_failures_are_serialized_without_lost_updates(self) -> None:
        record = hand_authored_fixtures()[0]
        self.repository.put_quarantined(record)
        workers = 6
        writes_per_worker = 10

        def write_failures(worker_id: int) -> None:
            for sequence in range(writes_per_worker):
                self.repository.record_validation_failure(
                    record.recipe_id,
                    f"worker_{worker_id}_failure_{sequence}",
                )

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(write_failures, worker) for worker in range(workers)]
            for future in futures:
                future.result(timeout=20.0)

        stats = self.repository.statistics(record.recipe_id)
        self.assertEqual(stats.pass_count, 0)
        self.assertEqual(stats.attempt_count, workers * writes_per_worker)
        self.assertEqual(stats.pass_rate, 0.0)


if __name__ == "__main__":
    unittest.main()
