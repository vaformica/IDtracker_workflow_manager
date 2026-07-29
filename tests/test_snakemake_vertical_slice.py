"""Tests for the isolated Snakemake architecture-reset spike."""

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SPIKE_ROOT = REPOSITORY_ROOT / "spikes" / "snakemake_vertical_slice"
STEP_PATH = SPIKE_ROOT / "step.py"
SPEC = importlib.util.spec_from_file_location("vertical_slice_step", STEP_PATH)
assert SPEC is not None and SPEC.loader is not None
STEP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STEP)


class SnakemakeVerticalSliceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.video = self.root / "video.mp4"
        self.toml = self.root / "video_A1.toml"
        self.video.write_bytes(b"fake video")
        self.toml.write_text('video = "video.mp4"\ncell = "A1"\n', encoding="utf-8")

    def test_receipt_hashes_every_input_without_modifying_it(self) -> None:
        original_video = self.video.read_bytes()

        receipt = STEP.build_receipt(
            step="idtracker",
            target="video_A1",
            input_paths=[self.video, self.toml],
        )

        self.assertTrue(receipt["simulated"])
        self.assertEqual(receipt["target"], "video_A1")
        self.assertEqual(len(receipt["inputs"]), 2)
        self.assertEqual(self.video.read_bytes(), original_video)

    def test_final_receipt_requires_explicit_approval(self) -> None:
        rejected = self.root / "rejected.json"
        rejected.write_text('{"decision": "RERUN_IDTRACKER"}', encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "APPROVED"):
            STEP.build_receipt(
                step="approve",
                target="video_A1",
                input_paths=[self.toml],
                decision_path=rejected,
            )

    @unittest.skipUnless(shutil.which("snakemake"), "Snakemake is optional")
    def test_snakemake_executes_the_isolated_example(self) -> None:
        work_directory = self.root / "work"
        config = self.root / "config.json"
        config.write_text(
            json.dumps(
                {
                    "video": str(SPIKE_ROOT / "fixtures" / "example_video.mp4"),
                    "toml": str(SPIKE_ROOT / "fixtures" / "example_A1.toml"),
                    "qc_decision": str(
                        SPIKE_ROOT / "fixtures" / "approved_qc.json"
                    ),
                    "target": "example_video_A1",
                    "work_directory": str(work_directory),
                }
            ),
            encoding="utf-8",
        )

        completed = subprocess.run(
            [
                "snakemake",
                "--snakefile",
                str(SPIKE_ROOT / "Snakefile"),
                "--configfile",
                str(config),
                "--cores",
                "1",
            ],
            capture_output=True,
            text=True,
            check=False,
            cwd=SPIKE_ROOT,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        final_receipt = work_directory / "final" / "approved_record.json"
        self.assertTrue(final_receipt.is_file())
        self.assertEqual(
            json.loads(final_receipt.read_text(encoding="utf-8"))[
                "qc_decision"
            ]["decision"],
            "APPROVED",
        )


if __name__ == "__main__":
    unittest.main()
