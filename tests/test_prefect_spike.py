"""Tests for the optional Prefect architecture spike."""

from importlib import metadata
from pathlib import Path
import sys
import unittest


SRC_DIRECTORY = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIRECTORY))

from idtracker_workflow_manager.prefect_spike import (
    SPIKE_STEPS,
    prefect_environment_status,
    validate_spike_request,
)


class PrefectSpikeTest(unittest.TestCase):
    def test_status_is_read_only_and_reports_ssh_boundary(self) -> None:
        status = prefect_environment_status(
            find_spec=lambda _: object(),
            version=lambda _: "3.99.0",
        )

        self.assertEqual(
            status,
            {
                "engine": "prefect",
                "installed": True,
                "version": "3.99.0",
                "execution_location": "firebird",
                "operator_transport": "ssh_json",
                "scientific_registry": "sqlite_remains_authoritative",
                "prototype_only": True,
            },
        )

    def test_status_handles_missing_distribution(self) -> None:
        def missing_version(_: str) -> str:
            raise metadata.PackageNotFoundError

        status = prefect_environment_status(
            find_spec=lambda _: object(),
            version=missing_version,
        )

        self.assertFalse(status["installed"])
        self.assertIsNone(status["version"])

    def test_request_validation_rejects_unknown_failure_step(self) -> None:
        with self.assertRaisesRegex(ValueError, "fail_step must be one of"):
            validate_spike_request("target_one", "invented")

    def test_request_validation_accepts_every_simulated_step(self) -> None:
        for step in SPIKE_STEPS:
            self.assertEqual(
                validate_spike_request(" target_one ", step),
                ("target_one", step),
            )
