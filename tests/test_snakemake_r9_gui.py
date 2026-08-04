"""Headless behavioral tests for the focused R9 GUI."""

import importlib.util
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
MODULE = ROOT / "spikes" / "snakemake_vertical_slice" / "r9" / "gui.py"
SPEC = importlib.util.spec_from_file_location("r9_gui", MODULE)
assert SPEC is not None and SPEC.loader is not None
R9 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(R9)


class R9GUIContractTest(unittest.TestCase):
    def test_missing_tomls_never_becomes_negative(self) -> None:
        self.assertEqual(
            R9.missing_toml_count({"selected_cells": 6, "approved_tomls": 2}),
            4,
        )
        self.assertEqual(
            R9.missing_toml_count({"selected_cells": 1, "approved_tomls": 2}),
            0,
        )

    def test_search_and_plain_language_filters_compose(self) -> None:
        row = {
            "video_filename": "Camera_1_20260701_FIGHT_ACT1.avi",
            "session": "20260701",
            "video_type": "fight",
            "state": "Setup incomplete",
            "next_action": "Review TOMLs",
            "selected_cells": 4,
            "approved_tomls": 2,
        }
        self.assertTrue(R9.row_matches(row, "fight 20260701", "Needs TOMLs"))
        self.assertFalse(R9.row_matches(row, "fight", "Ready for IDtracker"))

    def test_suggestions_require_selected_path_and_cell(self) -> None:
        tomls = [
            {
                "toml_path": "/firebird/video_A1.toml",
                "suggested_cell_label": "A1",
            },
            {
                "toml_path": "/firebird/video_A2.toml",
                "suggested_cell_label": "A2",
            },
        ]
        self.assertEqual(
            R9.suggested_attachments(
                tomls, {"/firebird/video_A1.toml"}, {"A1", "A2"}
            ),
            [{"cell_label": "A1", "toml_path": "/firebird/video_A1.toml"}],
        )

    def test_two_tomls_for_one_cell_are_refused(self) -> None:
        tomls = [
            {"toml_path": "/one.toml", "suggested_cell_label": "A1"},
            {"toml_path": "/two.toml", "suggested_cell_label": "A1"},
        ]
        with self.assertRaisesRegex(ValueError, "More than one TOML"):
            R9.suggested_attachments(
                tomls, {"/one.toml", "/two.toml"}, {"A1"}
            )

    def test_scan_summary_states_that_nothing_was_auto_approved(self) -> None:
        result = {
            "scan": {
                "scan_id": "scan-1", "discovered_count": 2,
                "changed_count": 1, "unstable_count": 3, "issue_count": 0,
            },
            "videos": [{"discovery_status": "DISCOVERED"}],
            "tomls": [{"discovery_status": "TOO_NEW"}],
        }
        summary = R9.scan_summary(result)
        self.assertIn("1 discovered", summary)
        self.assertIn("1 too new", summary)
        self.assertIn("3 too new/partial", summary)
        self.assertIn("No video, cell, or TOML was approved automatically", summary)

    def test_toml_rows_sort_by_every_visible_column(self) -> None:
        rows = [
            {
                "suggested_cell_label": "B2", "status": "Suggested",
                "toml_filename": "z.toml", "evidence": "filename match",
            },
            {
                "suggested_cell_label": "A1", "status": "Already approved",
                "toml_filename": "a.toml", "evidence": "exact path",
            },
        ]
        for column in ("cell", "status", "file", "evidence"):
            result = R9.sorted_tomls(rows, column, False)
            self.assertEqual(len(result), 2)
            self.assertEqual(result, R9.sorted_tomls(rows, column, False))
        self.assertEqual(R9.sorted_tomls(rows, "cell", False)[0]["suggested_cell_label"], "A1")
        self.assertEqual(R9.sorted_tomls(rows, "file", True)[0]["toml_filename"], "z.toml")


if __name__ == "__main__":
    unittest.main()
