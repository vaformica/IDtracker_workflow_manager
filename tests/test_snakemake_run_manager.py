"""Tests for R7 detached attempt history and configuration safety."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "spikes" / "snakemake_vertical_slice" / "r7" / "run_manager.py"
SPEC = importlib.util.spec_from_file_location("run_manager", MODULE)
assert SPEC is not None and SPEC.loader is not None
R7 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(R7)


class RunManagerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        for name in ("snakemake", "Snakefile", "r2.py", "target.json"):
            (self.root / name).write_text("test\n", encoding="utf-8")
        (self.root / "work").mkdir()
        self.config_path = self.root / "config.json"
        self.config = {
            "allowed_root": str(self.root),
            "database": str(self.root / "runs.sqlite"),
            "logs_directory": str(self.root / "logs"),
            "snakemake": str(self.root / "snakemake"),
            "snakefile": str(self.root / "Snakefile"),
            "r2_cli": str(self.root / "r2.py"),
            "qc_database": str(self.root / "qc.sqlite"),
            "targets": {
                "target-A1": {
                    "snakemake_config": str(self.root / "target.json"),
                    "working_directory": str(self.root / "work"),
                    "idtracker_receipt": str(self.root / "idtracker.json"),
                    "qc_receipt": str(self.root / "receipt.json"),
                }
            },
        }
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_client_can_select_only_server_configured_target(self) -> None:
        with self.assertRaisesRegex(ValueError, "not server-configured"):
            R7.submit(self.config_path, "arbitrary-command", "ssh-user")

    @mock.patch.object(R7.subprocess, "Popen")
    def test_failed_target_retry_creates_new_preserved_attempt(self, popen) -> None:
        popen.return_value.pid = 123
        first = R7.submit(self.config_path, "target-A1", "ssh-user")
        connection = R7.connect(Path(self.config["database"]))
        with connection:
            connection.execute(
                """
                UPDATE attempts SET state = 'FAILED',
                  error_message = 'SLURM test failure'
                WHERE attempt_id = ?
                """,
                (first["attempt_id"],),
            )
        second = R7.submit(self.config_path, "target-A1", "ssh-user")
        self.assertEqual(second["attempt_number"], 2)
        connection = R7.connect(Path(self.config["database"]))
        try:
            count = connection.execute(
                "SELECT COUNT(*) FROM attempts WHERE target_id = 'target-A1'"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 2)

    @mock.patch.object(R7.subprocess, "Popen")
    def test_active_attempt_cannot_be_double_submitted(self, popen) -> None:
        popen.return_value.pid = 123
        R7.submit(self.config_path, "target-A1", "ssh-user")
        with self.assertRaisesRegex(ValueError, "already has state QUEUED"):
            R7.submit(self.config_path, "target-A1", "ssh-user")

    @mock.patch.object(R7.subprocess, "Popen")
    def test_latest_log_returns_bounded_diagnostic_tail(self, popen) -> None:
        popen.return_value.pid = 123
        attempt = R7.submit(self.config_path, "target-A1", "ssh-user")
        Path(attempt["log_path"]).write_text(
            "\n".join(f"line {number}" for number in range(250)),
            encoding="utf-8",
        )
        output = R7.latest_log(
            Path(self.config["database"]), "target-A1", limit=20
        )
        self.assertEqual(len(output["last_lines"]), 20)
        self.assertEqual(output["last_lines"][-1], "line 249")


if __name__ == "__main__":
    unittest.main()
