"""Tests for authoritative Stage 12 IDtracker attempt management."""

import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


SRC_DIRECTORY = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIRECTORY))

from idtracker_workflow_manager.firebird_config import FirebirdBackendConfig
from idtracker_workflow_manager.idtracker_runs import (
    call_scheduler_adapter,
    export_idtracker_runs_csv,
    list_idtracker_runs,
    prepare_idtracker_run,
    transition_idtracker_run,
)
from idtracker_workflow_manager.registry import (
    create_tracking_target,
    initialize_database,
    upsert_video,
)
from idtracker_workflow_manager.remote_backend import (
    FirebirdBackend,
    PROTOCOL_VERSION,
    handle_request,
)
from idtracker_workflow_manager.toml_workflow import import_toml_version


class IDtrackerRunsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name).resolve()
        self.video_root = self.root / "videos"
        self.toml_root = self.root / "tomls"
        self.video_root.mkdir()
        self.toml_root.mkdir()
        self.registry_root = self.root / "registry"
        self.database = (
            self.registry_root / "database" / "idtracker_workflow.sqlite"
        )
        initialize_database(self.database)
        self.video_path = self.video_root / "Camera_fight.mp4"
        self.video_path.write_bytes(b"raw-video-unchanged")
        video = upsert_video(
            self.database,
            self.video_path,
            video_type="fight",
            created_by="setup-user",
        )
        self.target = create_tracking_target(
            self.database,
            video["video_id"],
            "A1",
            "fight",
            created_by="setup-user",
        )
        source_toml = self.toml_root / "Camera_fight_A1.toml"
        source_toml.write_text(
            f'video_path = "{self.video_path}"\n', encoding="utf-8"
        )
        attached = import_toml_version(
            self.database,
            source_path=source_toml,
            registry_directory=self.registry_root / "tomls" / "active",
            tracking_target_id=self.target["tracking_target_id"],
            created_by="setup-user",
            import_method="test",
            match_confidence="USER_APPROVED",
            match_evidence="test manual approval",
        )
        self.toml_version = attached["toml_version"]
        self.runs_directory = self.registry_root / "runs" / "idtracker"

    def _prepare(
        self, retry_of_idtracker_run_id: str | None = None
    ) -> dict:
        return prepare_idtracker_run(
            self.database,
            tracking_target_id=self.target["tracking_target_id"],
            runs_directory=self.runs_directory,
            created_by="lab-user",
            retry_of_idtracker_run_id=retry_of_idtracker_run_id,
        )

    def test_prepare_pins_approved_toml_and_writes_immutable_manifest(
        self,
    ) -> None:
        run = self._prepare()

        self.assertEqual(run["attempt_number"], 1)
        self.assertEqual(run["run_state"], "PREPARING")
        self.assertEqual(
            run["toml_version_id"], self.toml_version["toml_version_id"]
        )
        manifest_path = Path(run["submission_manifest_path"])
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(
            manifest["tracking_target_id"],
            self.target["tracking_target_id"],
        )
        self.assertEqual(
            manifest["toml_hash"], self.toml_version["toml_hash"]
        )
        self.assertEqual(manifest["video_path"], str(self.video_path))
        self.assertEqual(
            self.video_path.read_bytes(), b"raw-video-unchanged"
        )
        with sqlite3.connect(self.database) as connection:
            pointer = connection.execute(
                """
                SELECT current_idtracker_run_id FROM tracking_targets
                WHERE tracking_target_id = ?
                """,
                (self.target["tracking_target_id"],),
            ).fetchone()[0]
            history_count = connection.execute(
                "SELECT COUNT(*) FROM idtracker_run_state_history"
            ).fetchone()[0]
        self.assertEqual(pointer, run["idtracker_run_id"])
        self.assertEqual(history_count, 1)

    def test_prepare_rejects_duplicate_and_changed_registry_toml(self) -> None:
        self._prepare()
        with self.assertRaisesRegex(ValueError, "active IDtracker attempt"):
            self._prepare()

        other_target = create_tracking_target(
            self.database,
            self.target["video_id"],
            "A2",
            "fight",
            created_by="setup-user",
        )
        other_source = self.toml_root / "Camera_fight_A2.toml"
        other_source.write_text("threshold = 10\n", encoding="utf-8")
        other_version = import_toml_version(
            self.database,
            source_path=other_source,
            registry_directory=self.registry_root / "tomls" / "active",
            tracking_target_id=other_target["tracking_target_id"],
            created_by="setup-user",
            import_method="test",
            match_confidence="USER_APPROVED",
            match_evidence="test manual approval",
        )["toml_version"]
        Path(other_version["toml_registry_path"]).write_text(
            "threshold = 999\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "hash does not match"):
            prepare_idtracker_run(
                self.database,
                tracking_target_id=other_target["tracking_target_id"],
                runs_directory=self.runs_directory,
                created_by="lab-user",
            )

    def test_explicit_retry_is_new_attempt_and_preserves_failure(self) -> None:
        first = self._prepare()
        failed = transition_idtracker_run(
            self.database,
            first["idtracker_run_id"],
            new_state="FAILED",
            reason="scheduler rejected fixture",
            updated_by="lab-user",
            prefect_flow_run_id="flow-one",
            error_message="fixture failure",
        )
        second = self._prepare(first["idtracker_run_id"])

        self.assertEqual(failed["run_state"], "FAILED")
        self.assertEqual(second["attempt_number"], 2)
        self.assertEqual(
            second["retry_of_idtracker_run_id"], first["idtracker_run_id"]
        )
        rows = list_idtracker_runs(
            self.database,
            tracking_target_id=self.target["tracking_target_id"],
        )
        self.assertEqual(
            [row["run_state"] for row in rows], ["FAILED", "PREPARING"]
        )

    def test_transition_validation_preserves_state_history(self) -> None:
        run = self._prepare()
        queued = transition_idtracker_run(
            self.database,
            run["idtracker_run_id"],
            new_state="QUEUED",
            reason="submitted",
            updated_by="lab-user",
            prefect_flow_run_id="flow-one",
            scheduler_job_id="job-101",
        )
        running = transition_idtracker_run(
            self.database,
            run["idtracker_run_id"],
            new_state="RUNNING",
            reason="scheduler reports running",
            updated_by="lab-user",
        )
        complete = transition_idtracker_run(
            self.database,
            run["idtracker_run_id"],
            new_state="COMPLETE",
            reason="scheduler reports complete",
            updated_by="lab-user",
        )

        self.assertIsNotNone(queued["submitted_at"])
        self.assertIsNotNone(running["started_at"])
        self.assertIsNotNone(complete["completed_at"])
        with self.assertRaisesRegex(ValueError, "invalid IDtracker"):
            transition_idtracker_run(
                self.database,
                run["idtracker_run_id"],
                new_state="RUNNING",
                reason="invalid reversal",
                updated_by="lab-user",
            )
        with sqlite3.connect(self.database) as connection:
            history = connection.execute(
                """
                SELECT new_state FROM idtracker_run_state_history
                ORDER BY created_at, rowid
                """
            ).fetchall()
        self.assertEqual(
            [row[0] for row in history],
            ["PREPARING", "QUEUED", "RUNNING", "COMPLETE"],
        )

        report = export_idtracker_runs_csv(
            self.database, self.root / "idtracker_runs.csv"
        )
        report_text = report.read_text(encoding="utf-8")
        self.assertIn(run["idtracker_run_id"], report_text)
        self.assertIn("prefect_flow_run_id", report_text.splitlines()[0])

    def test_scheduler_adapter_command_is_fixed_and_requires_json(self) -> None:
        run = self._prepare()
        calls: list[list[str]] = []

        def runner(
            command: list[str], **_: object
        ) -> subprocess.CompletedProcess[str]:
            calls.append(command)
            return subprocess.CompletedProcess(
                command, 0, '{"scheduler_job_id":"987"}\n', ""
            )

        response = call_scheduler_adapter(
            "/server/admin/submit-idtracker",
            "submit",
            run,
            runner=runner,
        )

        self.assertEqual(response["scheduler_job_id"], "987")
        self.assertEqual(
            calls,
            [
                [
                    "/server/admin/submit-idtracker",
                    "submit",
                    "--manifest",
                    run["submission_manifest_path"],
                ]
            ],
        )
        self.assertNotIn(
            self.target["tracking_target_id"], " ".join(calls[0][:-1])
        )

    def test_backend_launch_refresh_failure_queue_and_retry(self) -> None:
        adapter_states = ["FAILED", "QUEUED"]
        adapter_calls: list[list[str]] = []

        def runner(
            command: list[str], **_: object
        ) -> subprocess.CompletedProcess[str]:
            adapter_calls.append(command)
            if command[1] == "submit":
                return subprocess.CompletedProcess(
                    command, 0, '{"scheduler_job_id":"job-42"}', ""
                )
            if command[1] == "status":
                state = adapter_states.pop(0)
                return subprocess.CompletedProcess(
                    command,
                    0,
                    json.dumps(
                        {
                            "run_state": state,
                            "error_message": (
                                "IDtracker fixture failed"
                                if state == "FAILED"
                                else None
                            ),
                        }
                    ),
                    "",
                )
            return subprocess.CompletedProcess(
                command, 0, '{"run_state":"CANCELLED"}', ""
            )

        def orchestrate(run_id: str, submit: object) -> dict:
            self.assertTrue(run_id.startswith("idrun_"))
            return {
                "prefect_flow_run_id": "prefect-flow-42",
                "flow_state": "Completed",
                "submission": submit(),
            }

        config = FirebirdBackendConfig.from_mapping(
            {
                "registry_root": str(self.registry_root),
                "video_roots": [str(self.video_root)],
                "toml_roots": [str(self.toml_root)],
                "idtracker_scheduler_adapter": "/server/admin/adapter",
            }
        )
        backend = FirebirdBackend(
            config,
            user_provider=lambda: "authenticated-lab-user",
            idtracker_runner=runner,
            orchestration_submitter=orchestrate,
        )

        launched = backend.launch_idtracker_run(
            tracking_target_id=self.target["tracking_target_id"]
        )
        self.assertEqual(launched["run_state"], "QUEUED")
        self.assertEqual(launched["scheduler_job_id"], "job-42")
        failed = backend.refresh_idtracker_run(
            idtracker_run_id=launched["idtracker_run_id"]
        )
        self.assertEqual(failed["run_state"], "FAILED")
        queue = backend.pipeline_queue()
        self.assertEqual(queue["items"][0]["state"], "IDtracker needs attention")
        self.assertEqual(queue["run_attention"][0]["cell_label"], "A1")
        retried = backend.launch_idtracker_run(
            tracking_target_id=self.target["tracking_target_id"],
            retry_of_idtracker_run_id=launched["idtracker_run_id"],
        )
        self.assertEqual(retried["attempt_number"], 2)
        self.assertEqual(
            retried["retry_of_idtracker_run_id"],
            launched["idtracker_run_id"],
        )
        cancelled = backend.cancel_idtracker_run(
            idtracker_run_id=retried["idtracker_run_id"]
        )
        self.assertEqual(cancelled["run_state"], "CANCELLED")
        self.assertTrue(
            all(call[0] == "/server/admin/adapter" for call in adapter_calls)
        )

    def test_protocol_never_accepts_client_scheduler_command(self) -> None:
        config = FirebirdBackendConfig.from_mapping(
            {
                "registry_root": str(self.registry_root),
                "video_roots": [str(self.video_root)],
                "idtracker_scheduler_adapter": "/server/admin/adapter",
            }
        )
        backend = FirebirdBackend(
            config, user_provider=lambda: "authenticated-lab-user"
        )
        response = handle_request(
            backend,
            {
                "protocol_version": PROTOCOL_VERSION,
                "request_id": "unsafe-command",
                "action": "launch_idtracker_run",
                "parameters": {
                    "tracking_target_id": self.target["tracking_target_id"],
                    "command": "rm something",
                },
            },
        )

        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["code"], "PROTOCOL_ERROR")

    def test_uncertain_scheduler_submission_is_stalled_not_retried(
        self,
    ) -> None:
        def failing_runner(
            command: list[str], **_: object
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                command, 1, "", "connection dropped after submit"
            )

        def orchestrate(_: str, submit: object) -> dict:
            submit()
            self.fail("the failing adapter should raise")

        config = FirebirdBackendConfig.from_mapping(
            {
                "registry_root": str(self.registry_root),
                "video_roots": [str(self.video_root)],
                "idtracker_scheduler_adapter": "/server/admin/adapter",
            }
        )
        backend = FirebirdBackend(
            config,
            user_provider=lambda: "authenticated-lab-user",
            idtracker_runner=failing_runner,
            orchestration_submitter=orchestrate,
        )

        response = handle_request(
            backend,
            {
                "protocol_version": PROTOCOL_VERSION,
                "request_id": "uncertain-submit",
                "action": "launch_idtracker_run",
                "parameters": {
                    "tracking_target_id": self.target["tracking_target_id"]
                },
            },
        )

        self.assertFalse(response["ok"])
        runs = list_idtracker_runs(self.database)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["run_state"], "STALLED")
        self.assertIn("see", runs[0]["error_message"])


if __name__ == "__main__":
    unittest.main()
