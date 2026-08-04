"""Headless tests for the R5 GUI contract."""

import importlib.util
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "spikes" / "snakemake_vertical_slice" / "r5" / "gui.py"
SPEC = importlib.util.spec_from_file_location("r5_gui", MODULE)
assert SPEC is not None and SPEC.loader is not None
GUI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GUI)


class R5GUIContractTest(unittest.TestCase):
    def test_only_state_valid_actions_are_available(self) -> None:
        self.assertEqual(
            GUI.available_actions("READY_FOR_QC"),
            ("details", "open_review", "approve", "reject"),
        )
        self.assertEqual(
            GUI.available_actions("REJECTED_NEEDS_CORRECTION"),
            ("details", "open_review", "retry"),
        )
        self.assertEqual(
            GUI.available_actions("ARTIFACT_HASH_MISMATCH"), ("details",)
        )
        self.assertEqual(
            GUI.available_actions("READY_FOR_POSTPROCESSING"),
            ("details", "run_analysis"),
        )

    def test_remote_command_quotes_operator_values(self) -> None:
        command = GUI.remote_shell_command(
            "/safe/test folder",
            "python3 workflow.py --config config.json",
            ["retry", "target A1", "IDTRACKER", "--reason", "bad ' identity"],
        )
        self.assertIn("cd '/safe/test folder'", command)
        self.assertIn("'target A1'", command)
        self.assertIn("'bad '\"'\"' identity'", command)

    def test_cache_is_addressed_by_verified_pdf_hash(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "review.pdf"
            path.write_bytes(b"%PDF cached")
            digest = GUI.sha256_path(path)
            self.assertEqual(
                GUI.cached_review_path(digest, Path(directory)),
                Path(directory) / f"{digest}.pdf",
            )
            with self.assertRaisesRegex(ValueError, "invalid"):
                GUI.cached_review_path("../bad", Path(directory))

    def test_next_review_skips_completed_and_unverified_rows(self) -> None:
        rows = [
            {
                "target": "just-approved",
                "state": "APPROVED_AWAITING_INCORPORATION",
                "artifacts_valid": True,
            },
            {
                "target": "bad-hash",
                "state": "READY_FOR_QC",
                "artifacts_valid": False,
            },
            {
                "target": "next-good",
                "state": "READY_FOR_QC",
                "artifacts_valid": True,
            },
        ]
        self.assertEqual(
            GUI.next_review_target(rows, "just-approved"), "next-good"
        )

    def test_queue_filters_are_plain_language_and_composable(self) -> None:
        rows = [
            {
                "target": "Camera_1_FIGHT_A1",
                "state": "READY_FOR_QC",
                "where": "6 of 8 — Ready for your review",
                "action": "Open the PDF and approve or reject",
                "artifacts_valid": True,
            },
            {
                "target": "Camera_2_BA_B2",
                "state": "FAILED_NEEDS_ATTENTION",
                "where": "3 of 8 — IDtracker failed",
                "action": "Inspect the failure",
                "artifacts_valid": False,
            },
        ]
        self.assertEqual(
            [row["target"] for row in GUI.filter_rows(
                rows, "fight", "Ready for review"
            )],
            ["Camera_1_FIGHT_A1"],
        )
        self.assertEqual(
            [row["target"] for row in GUI.filter_rows(
                rows, "", "Needs attention"
            )],
            ["Camera_2_BA_B2"],
        )

    def test_incorporation_summary_explains_test_scope_and_examples(self) -> None:
        preview = {
            "disposition": "ADD",
            "target_id": "video-A1",
            "dataset_path": "/test/copied.csv",
            "rows_before": 4,
            "rows_added": 2,
            "rows_after": 6,
            "proposed_rows_preview": [
                {"tracking_target_id": "video-A1", "idtracker_animal_id": "0"}
            ],
        }
        summary = GUI.incorporation_summary(preview)
        self.assertIn("Safe new result", summary)
        self.assertIn("production data will not change", summary)
        self.assertIn("Animal 0", summary)

        preview["disposition"] = "ALREADY_PRESENT_IDENTICALLY"
        self.assertIn("STOP", GUI.incorporation_summary(preview))


if __name__ == "__main__":
    unittest.main()
