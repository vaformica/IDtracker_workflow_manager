"""Tests for controlled R3 copied-data incorporation."""

import csv
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "spikes" / "snakemake_vertical_slice" / "r3" / "incorporate.py"
SPEC = importlib.util.spec_from_file_location("incorporate", MODULE)
assert SPEC is not None and SPEC.loader is not None
R3 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(R3)


class IncorporationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.results = self.root / "results.csv"
        self.results.write_text(
            "idtracker_animal_id,value\n0,10\n1,20\n", encoding="utf-8"
        )
        self.review = self.root / "review.pdf"
        self.review.write_bytes(b"%PDF test")
        self.database = self.root / "qc.sqlite"
        connection = sqlite3.connect(self.database)
        connection.executescript(
            """
            CREATE TABLE targets (
              target_id TEXT PRIMARY KEY, results_path TEXT,
              results_sha256 TEXT, review_sha256 TEXT);
            CREATE TABLE events (
              event_id INTEGER PRIMARY KEY, target_id TEXT, event_type TEXT,
              reviewer TEXT, created_at TEXT, results_sha256 TEXT,
              review_sha256 TEXT);
            """
        )
        connection.execute(
            "INSERT INTO targets VALUES (?, ?, ?, ?)",
            ("target-A1", str(self.results), R3.sha256_path(self.results), R3.sha256_path(self.review)),
        )
        connection.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
            (2, "target-A1", "APPROVED", "reviewer", "2026-07-29", R3.sha256_path(self.results), R3.sha256_path(self.review)),
        )
        connection.commit()
        connection.close()
        self.dataset = self.root / "copied_data.csv"
        self.dataset.write_text(
            "tracking_target_id,idtracker_animal_id,value\n", encoding="utf-8"
        )
        self.output = self.root / "preview"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def preview(self):
        return R3.create_preview(
            allowed_root=self.root,
            qc_database=self.database,
            target_id="target-A1",
            dataset=self.dataset,
            output_directory=self.output,
        )

    def test_preview_then_separate_confirmation_is_auditable(self) -> None:
        preview = self.preview()
        self.assertEqual(preview["rows_added"], 2)
        self.assertEqual(
            [row["idtracker_animal_id"] for row in preview["proposed_rows_preview"]],
            ["0", "1"],
        )
        self.assertEqual(self.dataset.read_text(encoding="utf-8").count("\n"), 1)

        receipt = R3.confirm_preview(
            allowed_root=self.root,
            preview_path=self.output / "preview.json",
            confirmation_token=preview["confirmation_token"],
            operator="ssh-user",
        )
        self.assertTrue(receipt["incorporated"])
        self.assertFalse(receipt["production_data"])
        self.assertEqual(receipt["confirmed_by"], "ssh-user")
        self.assertEqual(self.dataset.read_text(encoding="utf-8").count("\n"), 3)
        self.assertEqual(
            receipt,
            R3.confirm_preview(
                allowed_root=self.root,
                preview_path=self.output / "preview.json",
                confirmation_token=preview["confirmation_token"],
                operator="ssh-user",
            ),
        )

    def test_changed_dataset_or_bad_token_is_refused(self) -> None:
        preview = self.preview()
        with self.assertRaisesRegex(ValueError, "token"):
            R3.confirm_preview(
                allowed_root=self.root,
                preview_path=self.output / "preview.json",
                confirmation_token="wrong",
                operator="user",
            )
        self.dataset.write_text(
            "tracking_target_id,idtracker_animal_id,value\nother,0,1\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "changed after preview"):
            R3.confirm_preview(
                allowed_root=self.root,
                preview_path=self.output / "preview.json",
                confirmation_token=preview["confirmation_token"],
                operator="user",
            )

    def test_conflict_and_unapproved_target_are_refused(self) -> None:
        self.dataset.write_text(
            "tracking_target_id,idtracker_animal_id,value\ntarget-A1,0,999\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.preview()
        connection = sqlite3.connect(self.database)
        connection.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
            (3, "target-A1", "REJECTED", "reviewer", "2026-07-29", R3.sha256_path(self.results), R3.sha256_path(self.review)),
        )
        connection.commit()
        connection.close()
        with self.assertRaisesRegex(ValueError, "not APPROVED"):
            self.preview()

    def test_existing_lock_is_respected_and_not_removed(self) -> None:
        preview = self.preview()
        lock = self.dataset.with_suffix(".csv.lock")
        lock.write_text("other-user\n", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            R3.confirm_preview(
                allowed_root=self.root,
                preview_path=self.output / "preview.json",
                confirmation_token=preview["confirmation_token"],
                operator="user",
            )
        self.assertEqual(lock.read_text(encoding="utf-8"), "other-user\n")


if __name__ == "__main__":
    unittest.main()
