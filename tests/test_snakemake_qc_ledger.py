"""Tests for the isolated R2 human-QC ledger."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = (
    REPOSITORY_ROOT
    / "spikes"
    / "snakemake_vertical_slice"
    / "r2"
    / "qc_ledger.py"
)
SPEC = importlib.util.spec_from_file_location("qc_ledger", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
QC = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(QC)


class SnakemakeQCLedgerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.results = self.root / "results.csv"
        self.review = self.root / "review.pdf"
        self.results.write_text("animal,value\n0,1\n", encoding="utf-8")
        self.review.write_bytes(b"%PDF-1.4\ncopied review\n")
        self.receipt = self.root / "complete.json"
        self.receipt.write_text(
            json.dumps(
                {
                    "target": "target-A1",
                    "results": str(self.results),
                    "results_sha256": QC.sha256_path(self.results),
                    "review": str(self.review),
                    "review_sha256": QC.sha256_path(self.review),
                    "qc_status": "UNREVIEWED",
                    "production_data_incorporated": False,
                }
            ),
            encoding="utf-8",
        )
        self.ledger = QC.QCLedger(self.root / "qc.sqlite")

    def tearDown(self) -> None:
        self.ledger.close()
        self.temporary.cleanup()

    def test_import_queue_and_approval_pin_exact_artifacts(self) -> None:
        self.ledger.import_receipt(self.receipt, "ssh-user")
        self.assertEqual(self.ledger.status("target-A1")["status"], "READY_FOR_QC")

        self.ledger.decide("target-A1", "APPROVED", "reviewer", None)

        status = self.ledger.status("target-A1")
        self.assertEqual(status["status"], "APPROVED")
        self.assertEqual(status["next"], "AWAIT_R3_INCORPORATION")
        history = self.ledger.history("target-A1")
        self.assertEqual([row["event_type"] for row in history], ["IMPORTED", "APPROVED"])
        self.assertEqual(history[-1]["review_sha256"], QC.sha256_path(self.review))

    def test_changed_artifact_is_rejected_and_import_is_idempotent(self) -> None:
        self.ledger.import_receipt(self.receipt, "operator")
        self.ledger.import_receipt(self.receipt, "operator")
        self.assertEqual(len(self.ledger.history("target-A1")), 1)

        other = QC.QCLedger(self.root / "other.sqlite")
        try:
            self.results.write_text("changed\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "results hash"):
                other.import_receipt(self.receipt, "operator")
        finally:
            other.close()

    def test_rejection_requires_reason_and_retry_preserves_history(self) -> None:
        self.ledger.import_receipt(self.receipt, "operator")
        with self.assertRaisesRegex(ValueError, "requires a reason"):
            self.ledger.decide("target-A1", "REJECTED", "reviewer", None)

        self.ledger.decide(
            "target-A1", "REJECTED", "reviewer", "identity swap at frame 410"
        )
        self.ledger.request_retry(
            "target-A1", "IDTRACKER", "operator", "correct TOML and rerun"
        )

        self.assertEqual(
            [row["event_type"] for row in self.ledger.history("target-A1")],
            ["IMPORTED", "REJECTED", "RETRY_REQUESTED"],
        )
        self.assertEqual(
            self.ledger.status("target-A1")["next"], "RERUN_IDTRACKER"
        )
        with self.assertRaisesRegex(ValueError, "not ready"):
            self.ledger.decide("target-A1", "APPROVED", "reviewer", None)

        self.results.write_text("animal,value\n0,2\n", encoding="utf-8")
        corrected = json.loads(self.receipt.read_text(encoding="utf-8"))
        corrected["results_sha256"] = QC.sha256_path(self.results)
        self.receipt.write_text(json.dumps(corrected), encoding="utf-8")
        self.ledger.import_receipt(self.receipt, "operator")
        self.ledger.decide("target-A1", "APPROVED", "reviewer", None)
        self.assertEqual(
            [row["event_type"] for row in self.ledger.history("target-A1")],
            [
                "IMPORTED",
                "REJECTED",
                "RETRY_REQUESTED",
                "IMPORTED",
                "APPROVED",
            ],
        )

    def test_failure_can_retry_but_unreviewed_target_cannot(self) -> None:
        self.ledger.import_receipt(self.receipt, "operator")
        with self.assertRaisesRegex(ValueError, "only after"):
            self.ledger.request_retry("target-A1", "POSTPROCESS", "operator", "x")

        self.ledger.record_failure(
            "target-A1", "POSTPROCESS", "operator", "scheduler timeout"
        )
        self.ledger.request_retry(
            "target-A1", "POSTPROCESS", "operator", "scheduler restored"
        )
        self.assertEqual(
            self.ledger.status("target-A1")["status"], "RETRY_REQUESTED"
        )


if __name__ == "__main__":
    unittest.main()
