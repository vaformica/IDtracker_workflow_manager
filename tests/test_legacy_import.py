"""Tests for conservative Stage 7 existing-data inventory and review."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest


SRC_DIRECTORY = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIRECTORY))

from idtracker_workflow_manager.firebird_config import FirebirdBackendConfig
from idtracker_workflow_manager.legacy_import import (
    list_duplicate_candidates,
    list_orphan_sessions,
    list_toml_identity_reviews,
    scan_existing_data,
)
from idtracker_workflow_manager.registry import (
    connect_database,
    create_tracking_target,
    initialize_database,
    upsert_video,
)


class LegacyImportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name).resolve()
        self.legacy_root = self.root / "legacy"
        self.legacy_root.mkdir()
        self.registry_root = self.root / "registry"
        self.config = FirebirdBackendConfig.from_mapping(
            {
                "registry_root": str(self.registry_root),
                "video_roots": [str(self.legacy_root)],
                "toml_roots": [str(self.legacy_root)],
                "legacy_roots": [str(self.legacy_root)],
                "minimum_file_age_seconds": 0,
                "required_stable_scans": 1,
            }
        )
        initialize_database(self.config.database_path)
        self.video_path = self.legacy_root / "fight.mp4"
        self.video_path.write_bytes(b"registered video")
        video = upsert_video(
            self.config.database_path,
            self.video_path,
            video_type="fight",
            created_by="tester",
        )
        self.target = create_tracking_target(
            self.config.database_path,
            video["video_id"],
            "B3",
            "fight",
            created_by="tester",
        )

    def test_scan_drafts_only_exact_toml_identity_and_preserves_sources(
        self,
    ) -> None:
        exact = self.legacy_root / "exact.toml"
        exact.write_text(
            "video_paths = [\n"
            f'  "{self.video_path}",\n'
            "]\n"
            'cell_label = "B4"\n'
            'analysis_type = "fight"\n',
            encoding="utf-8",
        )
        filename_only = self.legacy_root / "uncertain_B3.toml"
        filename_only.write_text("threshold = 10\n", encoding="utf-8")
        conflicting = self.legacy_root / "conflicting.toml"
        conflicting.write_text(
            f'video_path = "{self.video_path}"\n'
            'cell_label = "B5"\n'
            'analysis_type = "fight"\n',
            encoding="utf-8",
        )
        conflicting.with_suffix(".metadata.json").write_text(
            json.dumps(
                {
                    "tracking_target_id": self.target[
                        "tracking_target_id"
                    ],
                    "cell_label": "B5",
                }
            ),
            encoding="utf-8",
        )
        unknown = self.legacy_root / "unknown_target.toml"
        unknown.write_text(
            f'video_path = "{self.video_path}"\n'
            'cell_label = "B5"\n'
            'analysis_type = "fight"\n'
            'tracking_target_id = "target_not_registered"\n',
            encoding="utf-8",
        )
        before = {
            path: path.read_bytes()
            for path in (
                self.video_path,
                exact,
                filename_only,
                conflicting,
                conflicting.with_suffix(".metadata.json"),
                unknown,
            )
        }

        first = scan_existing_data(
            self.config.database_path,
            self.config,
            authenticated_user="lab-user",
        )
        second = scan_existing_data(
            self.config.database_path,
            self.config,
            authenticated_user="lab-user",
        )

        reviews = list_toml_identity_reviews(self.config.database_path)
        by_name = {Path(row["toml_path"]).name: row for row in reviews}
        self.assertEqual(
            by_name["exact.toml"]["review_status"],
            "DRAFT_TARGET_CREATED",
        )
        self.assertEqual(
            by_name["uncertain_B3.toml"]["review_status"],
            "NEEDS_HUMAN_IDENTITY_REVIEW",
        )
        self.assertEqual(
            by_name["uncertain_B3.toml"]["evidence_level"],
            "CELL_LABEL_FILENAME_ONLY",
        )
        self.assertEqual(
            by_name["conflicting.toml"]["evidence_level"],
            "CONFLICTING_EXPLICIT_TARGET_METADATA",
        )
        self.assertEqual(
            by_name["unknown_target.toml"]["evidence_level"],
            "UNKNOWN_EXPLICIT_TARGET_ID",
        )
        with connect_database(self.config.database_path) as connection:
            drafts = connection.execute(
                """
                SELECT * FROM tracking_targets
                WHERE target_status = 'DRAFT_NEEDS_HUMAN_CONFIRMATION'
                """
            ).fetchall()
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["cell_label"], "B4")
        self.assertEqual(len(reviews), 4)
        self.assertEqual(first["toml_reviews"], second["toml_reviews"])
        for path, content in before.items():
            self.assertEqual(path.read_bytes(), content)

    def test_sessions_manifests_duplicates_and_reports_are_auditable(
        self,
    ) -> None:
        linked_session = self.legacy_root / "session_linked"
        linked_trajectory = (
            linked_session / "trajectories" / "trajectories.npy"
        )
        linked_trajectory.parent.mkdir(parents=True)
        linked_trajectory.write_bytes(b"trajectory")
        (linked_session / "session.json").write_text(
            json.dumps({"video_paths": [str(self.video_path)]}),
            encoding="utf-8",
        )
        run_attempt = self.legacy_root / "runs" / "attempt_1"
        run_attempt.mkdir(parents=True)
        (run_attempt / "run_metadata.json").write_text(
            json.dumps(
                {"tracking_target_id": self.target["tracking_target_id"]}
            ),
            encoding="utf-8",
        )
        (run_attempt / "session_path.txt").write_text(
            str(linked_session) + "\n",
            encoding="utf-8",
        )
        metadata_session = self.legacy_root / "session_metadata_match"
        metadata_session.mkdir()
        (metadata_session / "session.json").write_text(
            json.dumps(
                {
                    "video_path": str(self.video_path),
                    "cell_label": "B3",
                    "analysis_type": "fight",
                }
            ),
            encoding="utf-8",
        )
        metadata_trajectory = (
            metadata_session / "trajectories" / "trajectories.npy"
        )
        metadata_trajectory.parent.mkdir()
        metadata_trajectory.write_bytes(b"trajectory")
        incomplete_session = self.legacy_root / "session_incomplete"
        incomplete_session.mkdir()
        (incomplete_session / "session.json").write_text(
            json.dumps(
                {"tracking_target_id": self.target["tracking_target_id"]}
            ),
            encoding="utf-8",
        )
        orphan_trajectory = (
            self.legacy_root
            / "session_orphan"
            / "trajectories"
            / "trajectories.npy"
        )
        orphan_trajectory.parent.mkdir(parents=True)
        orphan_trajectory.write_bytes(b"trajectory")
        duplicate_a = self.legacy_root / "copy_a.mp4"
        duplicate_b = self.legacy_root / "copy_b.mp4"
        duplicate_a.write_bytes(b"a")
        duplicate_b.write_bytes(b"b")
        checksum = "a" * 64
        manifest = self.legacy_root / "globus_manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "files": [
                        {
                            "path": duplicate_a.name,
                            "stable_source_id": "globus-source-1",
                            "sha256": checksum,
                        },
                        {
                            "path": duplicate_b.name,
                            "stable_source_id": "globus-source-1",
                            "sha256": checksum,
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )

        result = scan_existing_data(
            self.config.database_path,
            self.config,
            authenticated_user="lab-user",
        )

        sessions = list_orphan_sessions(self.config.database_path)
        by_session = {Path(row["session_path"]).name: row for row in sessions}
        self.assertEqual(
            by_session["session_linked"]["review_status"],
            "LINKED_BY_EXACT_METADATA",
        )
        self.assertEqual(
            by_session["session_orphan"]["review_status"],
            "UNRESOLVED",
        )
        self.assertEqual(
            by_session["session_metadata_match"]["review_status"],
            "LINKED_BY_EXACT_METADATA",
        )
        self.assertEqual(
            by_session["session_incomplete"]["review_status"],
            "UNRESOLVED",
        )
        self.assertIn(
            "recognized trajectory output",
            by_session["session_incomplete"]["orphan_reason"],
        )
        duplicates = list_duplicate_candidates(self.config.database_path)
        self.assertEqual(
            {row["evidence_kind"] for row in duplicates},
            {"STABLE_SOURCE_ID", "SUPPLIED_SHA256"},
        )
        self.assertEqual(result["orphan_sessions"], 2)
        self.assertEqual(result["duplicate_candidates"], 2)
        orphan_report = result["reports"]["orphan_sessions"]
        duplicate_report = result["reports"]["duplicates_audit"]
        self.assertEqual(orphan_report["row_count"], 2)
        self.assertEqual(duplicate_report["row_count"], 2)
        self.assertTrue(Path(orphan_report["path"]).is_file())
        self.assertEqual(len(orphan_report["sha256"]), 64)

    def test_preserved_old_timestamp_still_requires_repeated_observation(
        self,
    ) -> None:
        nested_root = self.legacy_root / "overlapping"
        nested_root.mkdir()
        cautious_config = FirebirdBackendConfig.from_mapping(
            {
                "registry_root": str(self.registry_root),
                "video_roots": [str(self.legacy_root)],
                "toml_roots": [str(self.legacy_root)],
                "legacy_roots": [
                    str(self.legacy_root),
                    str(nested_root),
                ],
                "minimum_file_age_seconds": 0,
                "required_stable_scans": 2,
            }
        )
        source = nested_root / "preserved_timestamp.toml"
        source.write_text(
            f'video_path = "{self.video_path}"\n'
            'cell_label = "B6"\n'
            'analysis_type = "fight"\n',
            encoding="utf-8",
        )
        os.utime(source, (1_600_000_000, 1_600_000_000))

        first = scan_existing_data(
            self.config.database_path,
            cautious_config,
            authenticated_user="lab-user",
        )
        self.assertEqual(first["reviewable_files"], 0)
        self.assertEqual(first["toml_reviews"], 0)

        second = scan_existing_data(
            self.config.database_path,
            cautious_config,
            authenticated_user="lab-user",
        )
        reviews = list_toml_identity_reviews(self.config.database_path)
        self.assertGreater(second["reviewable_files"], 0)
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["review_status"], "DRAFT_TARGET_CREATED")


if __name__ == "__main__":
    unittest.main()
