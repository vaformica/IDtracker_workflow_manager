"""Tests for the Stage 3 Firebird JSON backend."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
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
from idtracker_workflow_manager.remote_backend import (
    PROTOCOL_VERSION,
    FirebirdBackend,
    handle_request,
)


class RemoteBackendTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name).resolve()
        self.video_root = self.root / "videos"
        self.video_root.mkdir()
        self.toml_root = self.root / "tomls"
        self.toml_root.mkdir()
        self.registry_root = self.root / "registry"
        self.config = FirebirdBackendConfig.from_mapping(
            {
                "registry_root": str(self.registry_root),
                "video_roots": [str(self.video_root)],
                "toml_roots": [str(self.toml_root)],
                "ffmpeg_executable": "/fake/ffmpeg",
                "minimum_file_age_seconds": 0,
                "required_stable_scans": 1,
            }
        )
        self.backend = FirebirdBackend(
            self.config,
            user_provider=lambda: "authenticated-lab-user",
            still_runner=self._fake_ffmpeg,
        )

    @staticmethod
    def _fake_ffmpeg(
        command: list[str], **_: object
    ) -> subprocess.CompletedProcess[str]:
        filter_value = command[command.index("-vf") + 1]
        if filter_value.endswith(",2000)"):
            Path(command[-1]).write_bytes(b"verified-png-content")
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(command, 1, "", "unavailable")

    def _request(self, action: str, parameters: dict[str, object]) -> dict:
        return handle_request(
            self.backend,
            {
                "protocol_version": PROTOCOL_VERSION,
                "request_id": "test-request",
                "action": action,
                "parameters": parameters,
            },
        )

    def test_health_reports_authenticated_remote_user_without_writes(self) -> None:
        response = self._request("health", {})

        self.assertTrue(response["ok"])
        self.assertEqual(
            response["data"]["authenticated_user"],
            "authenticated-lab-user",
        )
        self.assertFalse(self.registry_root.exists())

    def test_orchestration_status_is_read_only(self) -> None:
        response = self._request("orchestration_status", {})

        self.assertTrue(response["ok"])
        self.assertEqual(response["data"]["engine"], "prefect")
        self.assertEqual(response["data"]["operator_transport"], "ssh_json")
        self.assertTrue(response["data"]["prototype_only"])
        self.assertFalse(self.registry_root.exists())

    def test_remote_browsing_is_limited_to_configured_root(self) -> None:
        nested = self.video_root / "day_1"
        nested.mkdir()
        (nested / "fight.mp4").touch()
        (nested / "notes.txt").touch()

        response = self._request(
            "list_directory", {"remote_path": str(nested)}
        )

        self.assertTrue(response["ok"])
        self.assertEqual(
            response["data"]["entries"],
            [
                {
                    "name": "fight.mp4",
                    "path": str(nested / "fight.mp4"),
                    "kind": "video",
                }
            ],
        )

        outside_response = self._request(
            "list_directory", {"remote_path": str(self.root)}
        )
        self.assertFalse(outside_response["ok"])
        self.assertEqual(
            outside_response["error"]["code"],
            "PATH_OR_CONFIGURATION_ERROR",
        )

    def test_folder_search_is_limited_and_scopes_session_results(self) -> None:
        folder = self.video_root / "selected_day"
        folder.mkdir()
        in_folder = folder / "Camera_1_20260630_1342_FIGHT_ACT1.mp4"
        outside_folder = self.video_root / "Camera_2_20260630_1342_FIGHT_ACT1.mp4"
        in_folder.touch()
        outside_folder.touch()
        self.assertTrue(self._request("scan_files", {})["ok"])
        browsed = self._request("list_search_directory", {"remote_path": str(folder)})
        self.assertTrue(browsed["ok"])
        scoped = self._request(
            "find_session_workspace",
            {"date": "20260630", "act": "ACT1", "video_type": "fight", "search_root": str(folder)},
        )
        self.assertTrue(scoped["ok"])
        self.assertEqual(len(scoped["data"]["candidates"]), 1)
        self.assertEqual(scoped["data"]["candidates"][0]["video_path"], str(in_folder))

    def test_finder_browser_review_is_read_only_until_setup_is_approved(self) -> None:
        session = self.video_root / "20260701"
        session.mkdir()
        video = session / "Camera_1_20260701_1332_FIGHT_ACT1.mp4"
        video.write_bytes(b"video")
        toml = self.toml_root / "Camera_1_20260701_1332_FIGHT_ACT1_A1.toml"
        toml.write_text(f'video_path = "{video}"\n', encoding="utf-8")

        browser = self._request("list_session_browser", {"remote_path": str(session)})
        self.assertTrue(browser["ok"])
        self.assertEqual(browser["data"]["videos"][0]["workflow_status"], "Needs review")
        review = self._request("review_video_setup", {"video_path": str(video)})
        self.assertTrue(review["ok"])
        self.assertEqual(review["data"]["tomls"][0]["suggested_cell_label"], "A1")
        self.assertFalse(self.config.database_path.exists())

        approved = self._request(
            "approve_video_setup",
            {
                "video_path": str(video),
                "video_type": "fight",
                "cell_labels": ["A1"],
                "toml_attachments": [{"cell_label": "A1", "toml_path": str(toml)}],
            },
        )
        self.assertTrue(approved["ok"])
        self.assertEqual(approved["data"]["workflow_status"], "Ready to run")
        self.assertEqual(toml.read_text(encoding="utf-8"), f'video_path = "{video}"\n')
        self.assertEqual(
            self._request("list_session_browser", {"remote_path": str(session)})["data"]["videos"][0]["workflow_status"],
            "Ready to run",
        )

    def test_pipeline_queue_inventories_central_drop_without_writing(self) -> None:
        nested = self.video_root / "central" / "nightly"
        nested.mkdir(parents=True)
        video = nested / "Camera_1_20260701_1332_FIGHT_ACT1.mp4"
        video.touch()
        response = self._request("pipeline_queue", {})
        self.assertTrue(response["ok"])
        item = response["data"]["items"][0]
        self.assertEqual(item["session"], "20260701")
        self.assertEqual(item["state"], "Needs cell review")
        self.assertFalse(self.config.database_path.exists())

    def test_pipeline_queue_includes_configured_avi_videos(self) -> None:
        video = self.video_root / "Camera_1_20260701_1332_FIGHT_ACT1.avi"
        video.touch()

        response = self._request("pipeline_queue", {})

        self.assertTrue(response["ok"])
        self.assertEqual(
            response["data"]["items"][0]["video_filename"], video.name
        )

    def test_setup_approval_accepts_the_ba_cell_layout(self) -> None:
        video = self.video_root / "Camera_1_20260701_1316_ACT1.mp4"
        video.touch()
        response = self._request(
            "approve_video_setup",
            {
                "video_path": str(video), "video_type": "ba",
                "cell_labels": ["A1", "D5"], "toml_attachments": [],
            },
        )
        self.assertTrue(response["ok"])
        self.assertEqual(response["data"]["workflow_status"], "Setup incomplete")

    def test_session_finder_labels_registered_and_filename_candidates(self) -> None:
        registered_path = self.video_root / "Camera_1_20260630_1342_FIGHT_ACT1.mp4"
        discovered_path = self.video_root / "Camera_2_20260630_1500_FIGHT_ACT1.mp4"
        registered_path.touch()
        discovered_path.touch()
        self.assertTrue(self._request("scan_files", {})["ok"])
        registered = self._request(
            "register_video",
            {"video_path": str(registered_path), "video_type": "fight"},
        )
        self.assertTrue(registered["ok"])

        response = self._request(
            "find_session_workspace",
            {"date": "2026-06-30", "act": "ACT1", "video_type": "fight", "text": "Camera"},
        )

        self.assertTrue(response["ok"])
        candidates = response["data"]["candidates"]
        self.assertEqual(len(candidates), 2)
        self.assertEqual(candidates[0]["candidate_status"], "REGISTERED")
        self.assertEqual(candidates[0]["type_evidence"], "registered video type")
        self.assertIsNone(candidates[1]["video_id"])
        self.assertEqual(candidates[1]["type_evidence"], "provisional filename token")
        self.assertEqual(
            self._request("find_session_workspace", {"date": "bad"})["error"]["code"],
            "ACTION_ERROR",
        )

    def test_session_finder_proposes_toml_beneath_its_target(self) -> None:
        video = self.video_root / "Camera_1_20260630_1342_FIGHT_ACT1.mp4"
        video.write_bytes(b"video")
        registered = self._request(
            "register_video", {"video_path": str(video), "video_type": "fight"}
        )["data"]
        self.assertTrue(self._request("generate_still", {"video_id": registered["video_id"]})["ok"])
        target = self._request(
            "create_tracking_targets",
            {"video_id": registered["video_id"], "cell_labels": ["A1"], "analysis_type": "fight"},
        )["data"]["created"][0]
        toml = self.toml_root / "Camera_1_20260630_1342_FIGHT_ACT1_A1.toml"
        toml.write_text(f'video_path = "{video}"\n', encoding="utf-8")
        unrelated = self.toml_root / "Camera_9_20260630_1342_FIGHT_ACT1_A1.toml"
        unrelated.write_text("threshold = 10\n", encoding="utf-8")
        self.assertTrue(self._request("scan_files", {})["ok"])

        workspace = self._request(
            "find_session_workspace",
            {"date": "20260630", "act": "ACT1", "video_type": "fight"},
        )

        self.assertTrue(workspace["ok"])
        proposals = workspace["data"]["proposed_toml_matches"]
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0]["tracking_target_id"], target["tracking_target_id"])
        self.assertEqual(proposals[0]["cell_label"], "A1")
        self.assertIn("exact registered video path", proposals[0]["evidence"])

    def test_register_and_generate_still_use_server_identity_and_hash(self) -> None:
        video = self.video_root / "fight.mp4"
        video.touch()
        registered = self._request(
            "register_video",
            {"video_path": str(video), "video_type": "fight"},
        )
        self.assertTrue(registered["ok"])
        video_id = registered["data"]["video_id"]

        generated = self._request(
            "generate_still", {"video_id": video_id}
        )
        self.assertTrue(generated["ok"])
        expected_hash = hashlib.sha256(b"verified-png-content").hexdigest()
        self.assertEqual(generated["data"]["still_hash"], expected_hash)
        self.assertEqual(generated["data"]["still_frame_number"], 2000)
        self.assertTrue(Path(generated["data"]["still_png_path"]).is_file())

        with sqlite3.connect(self.config.database_path) as connection:
            created_by, stored_hash = connection.execute(
                "SELECT created_by, still_hash FROM videos"
            ).fetchone()
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        self.assertEqual(created_by, "authenticated-lab-user")
        self.assertEqual(stored_hash, expected_hash)
        self.assertEqual(integrity, "ok")

        audit_entries = [
            json.loads(line)
            for line in (
                self.registry_root / "logs" / "remote_mutations.jsonl"
            ).read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(
            {entry["authenticated_user"] for entry in audit_entries},
            {"authenticated-lab-user"},
        )
        self.assertEqual(
            [entry["action"] for entry in audit_entries],
            ["register_video", "generate_still"],
        )

    def test_client_cannot_supply_created_by(self) -> None:
        video = self.video_root / "fight.mp4"
        video.touch()
        response = self._request(
            "register_video",
            {
                "video_path": str(video),
                "video_type": "fight",
                "created_by": "pretend-user",
            },
        )

        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["code"], "PROTOCOL_ERROR")
        self.assertFalse(self.registry_root.exists())

    def test_target_request_cannot_supply_mac_cache_or_creator(self) -> None:
        response = self._request(
            "create_tracking_targets",
            {
                "video_id": "video_fake",
                "cell_labels": ["B3"],
                "analysis_type": "fight",
                "local_cache_path": "/Users/person/cache/still.png",
                "created_by": "pretend-user",
            },
        )

        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["code"], "PROTOCOL_ERROR")
        self.assertFalse(self.registry_root.exists())

    def test_scan_lists_new_video_without_registering_it(self) -> None:
        video = self.video_root / "globus_upload.mp4"
        video.touch()

        scan = self._request("scan_files", {})
        self.assertTrue(scan["ok"])
        self.assertEqual(scan["data"]["discovered_count"], 1)

        discoveries = self._request(
            "list_discoveries", {"file_kind": "video"}
        )
        self.assertEqual(
            discoveries["data"]["discoveries"][0]["canonical_path"],
            str(video),
        )
        videos = self._request("list_videos", {})
        self.assertEqual(videos["data"]["videos"], [])

        registered = self._request(
            "register_video",
            {"video_path": str(video), "video_type": "fight"},
        )
        self.assertTrue(registered["ok"])
        after_registration = self._request(
            "list_discoveries", {"file_kind": "video"}
        )
        self.assertEqual(
            after_registration["data"]["discoveries"],
            [],
        )

    def test_unregistration_and_target_removal_preserve_audit_history(self) -> None:
        unused = self.video_root / "wrong_file.mp4"
        unused.touch()
        self.assertTrue(self._request("scan_files", {})["ok"])
        registered_unused = self._request(
            "register_video", {"video_path": str(unused), "video_type": "fight"}
        )["data"]
        unregistered = self._request(
            "unregister_video",
            {"video_id": registered_unused["video_id"], "reason": "wrong camera file"},
        )
        self.assertTrue(unregistered["ok"])
        self.assertEqual(unregistered["data"]["status"], "UNREGISTERED")
        self.assertEqual(self._request("list_videos", {})["data"]["videos"], [])
        self.assertEqual(
            self._request("list_discoveries", {"file_kind": "video"})["data"]["discoveries"][0]["canonical_path"],
            str(unused),
        )

        video = self.video_root / "remove_cell.mp4"
        video.write_bytes(b"video")
        registered = self._request(
            "register_video", {"video_path": str(video), "video_type": "fight"}
        )["data"]
        self.assertTrue(self._request("generate_still", {"video_id": registered["video_id"]})["ok"])
        created = self._request(
            "create_tracking_targets",
            {"video_id": registered["video_id"], "cell_labels": ["A1"], "analysis_type": "fight"},
        )["data"]["created"][0]
        removed = self._request(
            "void_tracking_targets",
            {"tracking_target_ids": [created["tracking_target_id"]], "reason": "cell is empty"},
        )
        self.assertTrue(removed["ok"])
        self.assertEqual(removed["data"]["voided"][0]["target_status"], "VOIDED")
        visible = self._request(
            "list_tracking_targets", {"video_id": registered["video_id"]},
        )
        self.assertEqual(visible["data"]["targets"], [])
        restored = self._request(
            "restore_tracking_targets",
            {"tracking_target_ids": [created["tracking_target_id"]], "reason": "cell confirmed"},
        )
        self.assertTrue(restored["ok"])

    def test_duplicate_safe_target_creation_exports_latest_csv(self) -> None:
        video = self.video_root / "fight.mp4"
        video.write_bytes(b"video")
        registered = self._request(
            "register_video",
            {"video_path": str(video), "video_type": "fight"},
        )["data"]
        generated = self._request(
            "generate_still", {"video_id": registered["video_id"]}
        )
        self.assertTrue(generated["ok"])

        first = self._request(
            "create_tracking_targets",
            {
                "video_id": registered["video_id"],
                "cell_labels": ["B3", "A1"],
                "analysis_type": "fight",
            },
        )
        second = self._request(
            "create_tracking_targets",
            {
                "video_id": registered["video_id"],
                "cell_labels": ["b3", "A1"],
                "analysis_type": "fight",
            },
        )
        listed = self._request(
            "list_tracking_targets",
            {"video_id": registered["video_id"]},
        )

        self.assertTrue(first["ok"])
        self.assertEqual(len(first["data"]["created"]), 2)
        self.assertEqual(first["data"]["existing"], [])
        self.assertEqual(second["data"]["created"], [])
        self.assertEqual(len(second["data"]["existing"]), 2)
        self.assertEqual(len(listed["data"]["targets"]), 2)
        export_path = Path(first["data"]["export_path"])
        self.assertEqual(
            export_path.name, "tracking_targets_latest.csv"
        )
        self.assertTrue(export_path.is_file())
        self.assertEqual(
            hashlib.sha256(export_path.read_bytes()).hexdigest(),
            first["data"]["export_hash"],
        )
        audit_rows = [
            json.loads(line)
            for line in (
                self.registry_root / "logs" / "remote_mutations.jsonl"
            ).read_text(encoding="utf-8").splitlines()
        ]
        target_audits = [
            row
            for row in audit_rows
            if row["action"] == "create_tracking_targets"
        ]
        self.assertEqual(
            target_audits[-1]["authenticated_user"],
            "authenticated-lab-user",
        )
        Path(generated["data"]["still_png_path"]).write_bytes(b"tampered")
        rejected = self._request(
            "create_tracking_targets",
            {
                "video_id": registered["video_id"],
                "cell_labels": ["C1"],
                "analysis_type": "fight",
            },
        )
        self.assertFalse(rejected["ok"])
        self.assertIn("hash mismatch", rejected["error"]["message"])

    def test_protocol_version_mismatch_is_rejected(self) -> None:
        response = handle_request(
            self.backend,
            {
                "protocol_version": PROTOCOL_VERSION + 1,
                "action": "health",
                "parameters": {},
            },
        )
        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["code"], "PROTOCOL_ERROR")

    def test_remote_toml_inspection_and_manual_attachment(self) -> None:
        video = self.video_root / "fight.mp4"
        video.write_bytes(b"video")
        registered = self._request(
            "register_video",
            {"video_path": str(video), "video_type": "fight"},
        )["data"]
        self.assertTrue(
            self._request(
                "generate_still", {"video_id": registered["video_id"]}
            )["ok"]
        )
        target = self._request(
            "create_tracking_targets",
            {
                "video_id": registered["video_id"],
                "cell_labels": ["B3"],
                "analysis_type": "fight",
            },
        )["data"]["created"][0]
        source = self.toml_root / "settings_B3.toml"
        source.write_text(
            f'video_path = "{video}"\nthreshold = 10\n',
            encoding="utf-8",
        )
        scanned = self._request("scan_files", {})

        inspected = self._request(
            "inspect_toml", {"toml_path": str(source)}
        )
        attached = self._request(
            "attach_toml",
            {
                "toml_path": str(source),
                "tracking_target_id": target["tracking_target_id"],
            },
        )
        versions = self._request(
            "list_toml_versions",
            {"tracking_target_id": target["tracking_target_id"]},
        )

        self.assertTrue(inspected["ok"])
        self.assertTrue(scanned["ok"])
        self.assertEqual(
            inspected["data"]["suggestions"][0]["match_confidence"],
            "EXACT_VIDEO_PATH",
        )
        self.assertTrue(attached["ok"])
        self.assertEqual(attached["data"]["status"], "IMPORTED")
        version = attached["data"]["toml_version"]
        self.assertTrue(Path(version["toml_registry_path"]).is_file())
        self.assertTrue(Path(version["sidecar_metadata_path"]).is_file())
        self.assertEqual(len(versions["data"]["toml_versions"]), 1)
        self.assertEqual(
            source.read_text(encoding="utf-8").splitlines()[-1],
            "threshold = 10",
        )
        remaining_tomls = self._request(
            "list_discoveries", {"file_kind": "toml"}
        )
        self.assertEqual(remaining_tomls["data"]["discoveries"], [])

    def test_prepared_upload_is_user_scoped_and_hash_verified(self) -> None:
        prepared = self._request(
            "prepare_toml_upload", {"filename": "settings B3.toml"}
        )
        self.assertTrue(prepared["ok"])
        upload_path = Path(prepared["data"]["remote_upload_path"])
        self.assertTrue(
            upload_path.is_relative_to(
                self.config.toml_upload_directory
                / "authenticated-lab-user"
            )
        )
        upload_path.write_text("threshold = 10\n", encoding="utf-8")
        inspected = self._request(
            "inspect_toml", {"toml_path": str(upload_path)}
        )
        self.assertTrue(inspected["ok"])
        self.assertEqual(
            inspected["data"]["toml_hash"],
            hashlib.sha256(upload_path.read_bytes()).hexdigest(),
        )
        rejected = self._request(
            "prepare_toml_upload", {"filename": "../escape.toml"}
        )
        self.assertFalse(rejected["ok"])

    def test_existing_data_scan_returns_remote_review_reports(self) -> None:
        session = self.video_root / "old_session"
        trajectory = session / "trajectories" / "trajectories.npy"
        trajectory.parent.mkdir(parents=True)
        trajectory.write_bytes(b"trajectory")
        toml = self.toml_root / "unknown_B3.toml"
        toml.write_text("threshold = 10\n", encoding="utf-8")

        scanned = self._request("scan_existing_data", {})
        reviewed = self._request("list_legacy_reviews", {})
        exported = self._request("export_legacy_review_reports", {})

        self.assertTrue(scanned["ok"])
        self.assertEqual(scanned["data"]["orphan_sessions"], 1)
        self.assertTrue(
            Path(
                scanned["data"]["tracking_targets_export"]["path"]
            ).is_file()
        )
        self.assertTrue(reviewed["ok"])
        self.assertEqual(
            len(reviewed["data"]["toml_identity_reviews"]), 1
        )
        self.assertEqual(len(reviewed["data"]["orphan_sessions"]), 1)
        self.assertTrue(exported["ok"])
        reports = exported["data"]["reports"]
        self.assertTrue(Path(reports["orphan_sessions"]["path"]).is_file())
        self.assertTrue(
            Path(reports["toml_identity_review_needed"]["path"]).is_file()
        )

    def test_concurrent_remote_registrations_are_serialized_and_valid(self) -> None:
        videos = [
            self.video_root / "camera_1.mp4",
            self.video_root / "camera_2.mp4",
        ]
        for video in videos:
            video.touch()

        def register(video: Path) -> dict:
            return self._request(
                "register_video",
                {"video_path": str(video), "video_type": "fight"},
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(register, videos))

        self.assertTrue(all(response["ok"] for response in responses))
        with sqlite3.connect(self.config.database_path) as connection:
            count = connection.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        self.assertEqual(count, 2)
        self.assertEqual(integrity, "ok")

    def test_concurrent_duplicate_target_requests_are_idempotent(self) -> None:
        video = self.video_root / "fight.mp4"
        video.write_bytes(b"video")
        registered = self._request(
            "register_video",
            {"video_path": str(video), "video_type": "fight"},
        )["data"]
        self.assertTrue(
            self._request(
                "generate_still", {"video_id": registered["video_id"]}
            )["ok"]
        )

        def create_same_target(_: int) -> dict:
            return self._request(
                "create_tracking_targets",
                {
                    "video_id": registered["video_id"],
                    "cell_labels": ["B3"],
                    "analysis_type": "fight",
                },
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(create_same_target, range(2)))

        self.assertTrue(all(response["ok"] for response in responses))
        self.assertEqual(
            sorted(len(response["data"]["created"]) for response in responses),
            [0, 1],
        )
        with sqlite3.connect(self.config.database_path) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM tracking_targets"
            ).fetchone()[0]
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        self.assertEqual(count, 1)
        self.assertEqual(integrity, "ok")


if __name__ == "__main__":
    unittest.main()
