"""Safety tests for the resettable R8 action queue."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODULE = (
    ROOT
    / "spikes"
    / "snakemake_vertical_slice"
    / "r8"
    / "reset_test_queue.py"
)
SPEC = importlib.util.spec_from_file_location("reset_test_queue", MODULE)
assert SPEC is not None and SPEC.loader is not None
R8 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(R8)


class R8QueueTest(unittest.TestCase):
    def test_reset_path_must_stay_inside_explicit_root(self) -> None:
        with (
            tempfile.TemporaryDirectory() as root_directory,
            tempfile.TemporaryDirectory() as other_directory,
        ):
            root = Path(root_directory).resolve()
            inside = root / "snakemake_r8" / "work"
            self.assertEqual(R8.inside(inside, root), inside)
            with self.assertRaisesRegex(ValueError, "outside isolated"):
                R8.inside(Path(other_directory), root)

    def test_fixture_receipt_pins_artifact_hashes_and_stays_unreviewed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            results = root / "results.csv"
            review = root / "review.pdf"
            results.write_text("value\n1\n", encoding="utf-8")
            review.write_bytes(b"%PDF")
            receipt_path = R8.write_receipt(
                root, "R8_READY_FOR_REVIEW", results, review
            )
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertEqual(
                receipt["results_sha256"], R8.sha256_path(results)
            )
            self.assertEqual(receipt["qc_status"], "UNREVIEWED")
            self.assertFalse(receipt["production_data_incorporated"])


if __name__ == "__main__":
    unittest.main()
