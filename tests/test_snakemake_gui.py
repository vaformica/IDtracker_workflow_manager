"""Headless tests for the R5 GUI contract."""

import importlib.util
from pathlib import Path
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
            ("open_review", "approve", "reject"),
        )
        self.assertEqual(
            GUI.available_actions("REJECTED_NEEDS_CORRECTION"),
            ("open_review", "retry"),
        )
        self.assertEqual(
            GUI.available_actions("ARTIFACT_HASH_MISMATCH"), ()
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


if __name__ == "__main__":
    unittest.main()
