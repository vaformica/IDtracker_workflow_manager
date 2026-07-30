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


if __name__ == "__main__":
    unittest.main()
