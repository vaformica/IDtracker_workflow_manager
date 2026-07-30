"""Multi-target tests for the consolidated R4 operator interface."""

import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "spikes" / "snakemake_vertical_slice" / "r4" / "workflow.py"
SPEC = importlib.util.spec_from_file_location("workflow", MODULE)
assert SPEC is not None and SPEC.loader is not None
R4 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(R4)


class OperatorCLITest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.database = self.root / "qc.sqlite"
        connection = sqlite3.connect(self.database)
        connection.executescript(
            """
            CREATE TABLE targets (
              target_id TEXT PRIMARY KEY, results_path TEXT,
              results_sha256 TEXT, review_path TEXT, review_sha256 TEXT);
            CREATE TABLE events (
              event_id INTEGER PRIMARY KEY, target_id TEXT, event_type TEXT);
            """
        )
        for number, (target, event) in enumerate(
            (
                ("approved", "APPROVED"),
                ("rejected", "REJECTED"),
                ("failed", "FAILED"),
            ),
            1,
        ):
            results = self.root / f"{target}.csv"
            review = self.root / f"{target}.pdf"
            results.write_text("idtracker_animal_id\n0\n", encoding="utf-8")
            review.write_bytes(b"%PDF")
            connection.execute(
                "INSERT INTO targets VALUES (?, ?, ?, ?, ?)",
                (
                    target,
                    str(results),
                    R4.sha256_path(results),
                    str(review),
                    R4.sha256_path(review),
                ),
            )
            connection.execute(
                "INSERT INTO events VALUES (?, ?, ?)",
                (number, target, event),
            )
        connection.commit()
        connection.close()
        self.config = {
            "allowed_root": str(self.root),
            "qc_database": str(self.database),
            "r2_cli": str(self.root / "r2.py"),
            "r3_cli": str(self.root / "r3.py"),
        }

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_three_targets_show_distinct_next_actions(self) -> None:
        statuses = {
            row["target"]: row for row in R4.target_statuses(self.config)
        }
        self.assertEqual(
            statuses["approved"]["next"], "PREVIEW_INCORPORATION"
        )
        self.assertEqual(
            statuses["rejected"]["next"], "CORRECT_AND_RETRY"
        )
        self.assertEqual(
            statuses["failed"]["next"], "INSPECT_AND_RETRY"
        )

    def test_changed_artifact_overrides_workflow_state(self) -> None:
        (self.root / "approved.csv").write_text("changed\n", encoding="utf-8")
        status = {
            row["target"]: row for row in R4.target_statuses(self.config)
        }["approved"]
        self.assertEqual(status["state"], "ARTIFACT_HASH_MISMATCH")
        self.assertEqual(status["next"], "STOP_AND_INVESTIGATE")

    def test_display_text_is_plain_language_and_numbered(self) -> None:
        where, action = R4.display_text("RUNNING")
        self.assertEqual(where, "4 of 8 — IDtracker is running")
        self.assertEqual(action, "No action needed")
        where, action = R4.display_text("READY_FOR_QC")
        self.assertEqual(where, "6 of 8 — Ready for your review")
        self.assertIn("approve or reject", action)
        where, action = R4.display_text("POSTPROCESSING")
        self.assertEqual(where, "5 of 8 — Creating results and review PDF")
        where, action = R4.display_text("READY_FOR_POSTPROCESSING")
        self.assertEqual(action, "Run the Python analysis")


if __name__ == "__main__":
    unittest.main()
