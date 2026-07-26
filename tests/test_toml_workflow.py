"""Tests for conservative TOML evidence and versioned registry imports."""

import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest


SRC_DIRECTORY = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIRECTORY))

from idtracker_workflow_manager.registry import (
    create_tracking_target,
    initialize_database,
    upsert_video,
)
from idtracker_workflow_manager.toml_workflow import (
    import_toml_version,
    list_toml_versions,
    suggest_target_matches,
)


class TomlWorkflowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.database = self.root / "registry.sqlite"
        initialize_database(self.database)
        self.video_path = self.root / "Camera_fight.mp4"
        video = upsert_video(
            self.database,
            self.video_path,
            video_type="fight",
            created_by="tester",
        )
        self.target = create_tracking_target(
            self.database,
            video["video_id"],
            "B3",
            "fight",
            created_by="tester",
        )

    def test_matching_priority_uses_content_before_filename(self) -> None:
        toml_path = self.root / "misleading_B3.toml"
        toml_path.write_text(
            f'video_path = "{self.video_path}"\n'
            '# ignored = "/wrong/commented_video.mp4"\n',
            encoding="utf-8",
        )

        suggestions = suggest_target_matches(self.database, toml_path)

        self.assertEqual(
            suggestions[0]["tracking_target_id"],
            self.target["tracking_target_id"],
        )
        self.assertEqual(suggestions[0]["rank"], 2)
        self.assertEqual(
            suggestions[0]["match_confidence"], "EXACT_VIDEO_PATH"
        )

        toml_path.with_suffix(".metadata.json").write_text(
            json.dumps(
                {"tracking_target_id": self.target["tracking_target_id"]}
            ),
            encoding="utf-8",
        )
        sidecar_suggestions = suggest_target_matches(
            self.database, toml_path
        )
        self.assertEqual(sidecar_suggestions[0]["rank"], 1)
        self.assertEqual(
            sidecar_suggestions[0]["match_confidence"], "EXACT_SIDECAR"
        )

    def test_import_preserves_source_writes_sidecar_and_versions(self) -> None:
        source = self.root / "source.toml"
        original = b'threshold = 10\n'
        source.write_bytes(original)
        registry = self.root / "registry_tomls"

        first = import_toml_version(
            self.database,
            source_path=source,
            registry_directory=registry,
            tracking_target_id=self.target["tracking_target_id"],
            created_by="lab-user",
            import_method="remote_firebird_selection",
            match_confidence="MANUAL",
            match_evidence="explicit manual attachment",
        )
        duplicate = import_toml_version(
            self.database,
            source_path=source,
            registry_directory=registry,
            tracking_target_id=self.target["tracking_target_id"],
            created_by="lab-user",
            import_method="remote_firebird_selection",
            match_confidence="MANUAL",
            match_evidence="explicit manual attachment",
        )
        source.write_bytes(b"threshold = 11\n")
        second = import_toml_version(
            self.database,
            source_path=source,
            registry_directory=registry,
            tracking_target_id=self.target["tracking_target_id"],
            created_by="lab-user",
            import_method="remote_firebird_selection",
            match_confidence="MANUAL",
            match_evidence="explicit manual attachment",
        )

        self.assertEqual(first["status"], "IMPORTED")
        self.assertEqual(duplicate["status"], "ALREADY_IMPORTED")
        self.assertEqual(second["status"], "IMPORTED")
        self.assertEqual(source.read_bytes(), b"threshold = 11\n")
        versions = list_toml_versions(
            self.database,
            tracking_target_id=self.target["tracking_target_id"],
        )
        self.assertEqual([row["toml_version_number"] for row in versions], [1, 2])
        self.assertEqual([row["is_current"] for row in versions], [0, 1])
        first_copy = Path(versions[0]["toml_registry_path"])
        self.assertEqual(first_copy.read_bytes(), original)
        sidecar = json.loads(
            Path(versions[0]["sidecar_metadata_path"]).read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            sidecar["tracking_target_id"], self.target["tracking_target_id"]
        )
        self.assertEqual(sidecar["cell_label"], "B3")
        self.assertEqual(sidecar["analysis_type"], "fight")
        self.assertEqual(sidecar["toml_hash"], versions[0]["toml_hash"])
        self.assertEqual(
            Path(sidecar["original_toml_path"]), source.resolve()
        )
        with sqlite3.connect(self.database) as connection:
            current_version_id = connection.execute(
                """
                SELECT current_toml_version_id
                FROM tracking_targets
                WHERE tracking_target_id = ?
                """,
                (self.target["tracking_target_id"],),
            ).fetchone()[0]
        self.assertEqual(
            current_version_id,
            versions[1]["toml_version_id"],
        )


if __name__ == "__main__":
    unittest.main()
