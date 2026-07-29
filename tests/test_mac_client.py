"""Tests for GUI-independent Stage 4 macOS workflows."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest


SRC_DIRECTORY = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIRECTORY))

from idtracker_workflow_manager.mac_client import (
    BatchRegistrationError,
    ConnectionProfile,
    ConnectionProfileStore,
    DisposableStillCache,
    filename_for_display,
    layout_position_labels,
    RemoteIntakeService,
    table_row_matches_query,
    VideoRegistration,
    find_local_tomls,
    layout_position_count,
    selected_position_labels,
)
from idtracker_workflow_manager.remote_backend import (
    BACKEND_NAME,
    PROTOCOL_VERSION,
)
from idtracker_workflow_manager.ssh_transport import (
    SSHClientConfig,
    SSHTransportError,
)


class FakeTransport:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.fail_path: str | None = None
        self.uploaded_hash: str | None = None

    def request(self, action: str, parameters: dict | None = None) -> dict:
        parameters = parameters or {}
        self.calls.append((action, parameters))
        if action == "health":
            return {
                "backend": BACKEND_NAME,
                "protocol_version": PROTOCOL_VERSION,
                "authenticated_user": "lab-user",
                "video_roots": ["/firebird/videos"],
            }
        if action == "scan_files":
            return {
                "scan_id": "scan_1",
                "discovered_count": 1,
                "changed_count": 0,
                "unstable_count": 0,
                "issue_count": 0,
            }
        if action == "list_discoveries":
            kind = parameters["file_kind"]
            path = (
                "/firebird/videos/fight.mp4"
                if kind == "video"
                else "/firebird/tomls/fight_B3.toml"
            )
            return {
                "discoveries": [
                    {
                        "file_kind": kind,
                        "canonical_path": path,
                        "discovery_status": "DISCOVERED",
                    }
                ]
            }
        if action == "register_video":
            if parameters["video_path"] == self.fail_path:
                raise SSHTransportError("permission denied")
            return {
                "video_id": f"video_{len(self.calls)}",
                "video_path": parameters["video_path"],
                "video_type": parameters["video_type"],
            }
        if action == "generate_still":
            content = b"png"
            return {
                "video_id": parameters["video_id"],
                "video_path": "/firebird/videos/fight.mp4",
                "still_png_path": "/firebird/registry/stills/fight.png",
                "still_hash": hashlib.sha256(content).hexdigest(),
                "still_frame_number": 2000,
                "still_generation_status": "SUCCESS",
            }
        if action == "get_still_status":
            return {"still_generation_status": "NOT_ATTEMPTED"}
        if action == "list_directory":
            return {"path": None, "entries": []}
        if action == "find_session_workspace":
            return {
                "candidates": [{"video_path": "/firebird/videos/fight.mp4"}],
                "targets": [],
                "toml_versions": [],
                "unattached_tomls": [],
            }
        if action == "list_session_browser":
            return {
                "path": parameters.get("remote_path"),
                "parent_path": None,
                "directories": [],
                "videos": [{"video_filename": "fight.mp4", "workflow_status": "Needs review"}],
            }
        if action == "pipeline_queue":
            return {"items": [{"video_filename": "fight.mp4", "state": "Needs cell review"}]}
        if action == "review_video_setup":
            return {
                "video_path": parameters["video_path"],
                "cells": [],
                "tomls": [],
            }
        if action == "approve_video_setup":
            return {
                "workflow_status": "Ready to run",
                "created_targets": 1,
                "imported_tomls": 1,
            }
        if action == "list_tracking_targets":
            return {
                "targets": [
                    {
                        "tracking_target_id": "target_1",
                        "video_id": parameters["video_id"],
                        "cell_label": "B3",
                        "analysis_type": "fight",
                    }
                ]
            }
        if action == "create_tracking_targets":
            return {
                "created": [
                    {
                        "tracking_target_id": "target_2",
                        "cell_label": parameters["cell_labels"][0],
                    }
                ],
                "existing": [],
                "export_path": (
                    "/firebird/exports/tracking_targets_latest.csv"
                ),
                "export_hash": "a" * 64,
            }
        if action == "export_tracking_targets":
            return {
                "output_path": (
                    "/firebird/exports/tracking_targets_latest.csv"
                ),
                "output_hash": "a" * 64,
            }
        if action == "prepare_toml_upload":
            return {
                "remote_upload_path": (
                    "/firebird/uploads/upload_1__"
                    + parameters["filename"]
                )
            }
        if action == "inspect_toml":
            return {
                "toml_path": parameters["toml_path"],
                "toml_hash": self.uploaded_hash or "b" * 64,
                "suggestions": [
                    {
                        "tracking_target_id": "target_1",
                        "match_confidence": "EXACT_VIDEO_PATH",
                        "match_evidence": "exact video path",
                    }
                ],
            }
        if action == "attach_toml":
            return {
                "status": "IMPORTED",
                "toml_version": {
                    "toml_version_id": "toml_1",
                    "tracking_target_id": parameters[
                        "tracking_target_id"
                    ],
                    "toml_version_number": 1,
                },
            }
        if action == "list_toml_versions":
            return {"toml_versions": []}
        if action == "scan_existing_data":
            return {
                "legacy_scan_id": "legacyscan_1",
                "files_seen": 4,
                "issue_count": 0,
                "toml_reviews": 1,
                "orphan_sessions": 1,
                "duplicate_candidates": 0,
                "reports": {},
            }
        if action == "list_legacy_reviews":
            return {
                "orphan_sessions": [{"session_path": "/legacy/session"}],
                "toml_identity_reviews": [
                    {"toml_path": "/legacy/settings.toml"}
                ],
                "duplicate_candidates": [],
            }
        if action == "export_legacy_review_reports":
            return {
                "reports": {
                    "orphan_sessions": {
                        "path": "/registry/exports/orphan_sessions.csv",
                        "row_count": 1,
                    }
                }
            }
        raise AssertionError(f"unexpected action: {action}")


class MacClientTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        self.ssh_config = SSHClientConfig(
            host="firebird",
            user="lab-user",
            remote_command="/shared/bin/backend",
            remote_config_path="/shared/config.json",
        )
        self.transport = FakeTransport()
        self.cache = DisposableStillCache(self.root / "cache")

    def _service(self, downloader=None, uploader=None) -> RemoteIntakeService:
        arguments = {}
        if downloader is not None:
            arguments["downloader"] = downloader
        if uploader is not None:
            arguments["uploader"] = uploader
        return RemoteIntakeService(
            self.transport,
            ssh_config=self.ssh_config,
            cache=self.cache,
            **arguments,
        )

    def test_profile_round_trip_is_atomic_and_private(self) -> None:
        store = ConnectionProfileStore(self.root / "settings" / "profile.json")
        profile = ConnectionProfile(
            host="firebird",
            user="lab-user",
            remote_command="/shared/bin/backend",
            remote_config_path="/shared/config.json",
        )

        store.save(profile)

        self.assertEqual(store.load(), profile)
        self.assertEqual(store.path.stat().st_mode & 0o777, 0o600)
        saved = json.loads(store.path.read_text(encoding="utf-8"))
        self.assertNotIn("password", saved)

    def test_connection_and_scan_keep_video_and_toml_queues_separate(self) -> None:
        service = self._service()

        health = service.check_connection()
        result = service.scan_and_list()

        self.assertEqual(health["authenticated_user"], "lab-user")
        self.assertEqual(result["videos"][0]["file_kind"], "video")
        self.assertEqual(result["tomls"][0]["file_kind"], "toml")
        self.assertEqual(
            [call[0] for call in self.transport.calls],
            ["health", "scan_files", "list_discoveries", "list_discoveries"],
        )

    def test_session_finder_uses_one_read_only_request(self) -> None:
        result = self._service().find_session_workspace(
            date="2026-06-30", act="ACT1", video_type="fight", text="Camera",
        )

        self.assertEqual(result["candidates"][0]["video_path"], "/firebird/videos/fight.mp4")
        self.assertEqual(
            self.transport.calls,
            [("find_session_workspace", {"date": "2026-06-30", "act": "ACT1", "video_type": "fight", "text": "Camera", "search_root": ""})],
        )

    def test_finder_style_setup_uses_review_then_one_approval_request(self) -> None:
        service = self._service()

        browser = service.browse_session("/firebird/videos/day")
        review = service.review_video_setup("/firebird/videos/fight.mp4")
        approved = service.approve_video_setup(
            video_path="/firebird/videos/fight.mp4",
            video_type="fight",
            cell_labels=["A1"],
            toml_attachments=[{"cell_label": "A1", "toml_path": "/firebird/tomls/fight_A1.toml"}],
        )

        self.assertEqual(browser["videos"][0]["workflow_status"], "Needs review")
        self.assertEqual(review["video_path"], "/firebird/videos/fight.mp4")
        self.assertEqual(approved["workflow_status"], "Ready to run")
        self.assertEqual(
            [call[0] for call in self.transport.calls],
            ["list_session_browser", "review_video_setup", "approve_video_setup"],
        )

    def test_pipeline_queue_uses_one_central_request(self) -> None:
        items = self._service().pipeline_queue()
        self.assertEqual(items[0]["state"], "Needs cell review")
        self.assertEqual(self.transport.calls, [("pipeline_queue", {})])

    def test_batch_registration_retains_confirmed_partial_results(self) -> None:
        self.transport.fail_path = "/firebird/videos/second.mp4"
        registrations = [
            VideoRegistration("/firebird/videos/first.mp4", "ba"),
            VideoRegistration("/firebird/videos/second.mp4", "fight"),
        ]

        with self.assertRaises(BatchRegistrationError) as caught:
            self._service().register_videos(registrations)

        self.assertEqual(len(caught.exception.completed), 1)
        self.assertEqual(
            caught.exception.failed.video_path,
            "/firebird/videos/second.mp4",
        )

    def test_still_download_retains_authoritative_paths(self) -> None:
        def downloader(
            config: SSHClientConfig,
            *,
            remote_path: str,
            expected_sha256: str,
            cache_directory: Path,
        ) -> Path:
            self.assertEqual(config, self.ssh_config)
            destination = Path(cache_directory) / "verified.png"
            destination.write_bytes(b"png")
            return destination

        preview = self._service(downloader).prepare_still("video_1")

        self.assertEqual(
            preview.video_path, "/firebird/videos/fight.mp4"
        )
        self.assertEqual(
            preview.remote_still_path,
            "/firebird/registry/stills/fight.png",
        )
        self.assertTrue(preview.local_cache_path.is_file())
        preview.verify_local_cache()
        preview.local_cache_path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            preview.verify_local_cache()

    def test_cache_clear_requires_marker_and_never_follows_directories(self) -> None:
        self.cache.directory.mkdir()
        (self.cache.directory / "unrelated.txt").write_text(
            "keep", encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "non-empty unmarked"):
            self.cache.initialize()
        with self.assertRaisesRegex(ValueError, "refusing"):
            self.cache.clear()
        (self.cache.directory / "unrelated.txt").unlink()
        self.cache.directory.rmdir()
        self.cache.initialize()
        (self.cache.directory / "still.png").write_bytes(b"png")
        self.assertEqual(self.cache.clear(), 1)
        self.assertTrue(self.cache.marker_path.is_file())
        unexpected = self.cache.directory / "unexpected"
        unexpected.mkdir()
        with self.assertRaisesRegex(ValueError, "unexpected cache directory"):
            self.cache.clear()

    def test_layout_positions_require_explicit_unique_labels(self) -> None:
        self.assertEqual(layout_position_count("ba"), 20)
        self.assertEqual(layout_position_count("fight"), 12)
        self.assertEqual(
            layout_position_labels("ba"),
            (
                "A1", "A2", "A3", "A4", "A5",
                "B1", "B2", "B3", "B4", "B5",
                "C1", "C2", "C3", "C4", "C5",
                "D1", "D2", "D3", "D4", "D5",
            ),
        )
        self.assertEqual(
            layout_position_labels("fight"),
            (
                "A1", "A2", "A3", "A4",
                "B1", "B2", "B3", "B4",
                "C1", "C2", "C3", "C4",
            ),
        )
        self.assertEqual(layout_position_count("other"), 0)
        with self.assertRaisesRegex(ValueError, "position 1"):
            selected_position_labels([(True, ""), (False, "")])
        with self.assertRaisesRegex(ValueError, "duplicates"):
            selected_position_labels([(True, "b3"), (True, "B3")])
        self.assertEqual(
            selected_position_labels([(True, "b3"), (False, "")]),
            ["B3"],
        )

    def test_filename_display_and_table_search_are_compact(self) -> None:
        self.assertEqual(
            filename_for_display("/firebird/videos/fight.mp4"),
            "fight.mp4",
        )
        self.assertTrue(
            table_row_matches_query(("fight.mp4", "Registered"), "fight")
        )
        self.assertTrue(
            table_row_matches_query(("fight.mp4", "Registered"), "REGISTER")
        )
        self.assertFalse(
            table_row_matches_query(("fight.mp4", "Registered"), "ba")
        )

    def test_remote_target_workflow_never_submits_cache_path(self) -> None:
        service = self._service()

        existing = service.list_targets("video_1")
        result = service.create_targets(
            video_id="video_1",
            cell_labels=["b3"],
            analysis_type="fight",
        )

        self.assertEqual(existing[0]["cell_label"], "B3")
        self.assertEqual(result["created"][0]["cell_label"], "B3")
        action, parameters = self.transport.calls[-1]
        self.assertEqual(action, "create_tracking_targets")
        self.assertEqual(
            parameters,
            {
                "video_id": "video_1",
                "cell_labels": ["B3"],
                "analysis_type": "fight",
            },
        )
        self.assertNotIn("cache", json.dumps(parameters).lower())

    def test_local_toml_upload_is_hash_verified_before_attachment(self) -> None:
        source = self.root / "settings.toml"
        source.write_text("threshold = 10\n", encoding="utf-8")

        def uploader(
            config: SSHClientConfig,
            *,
            local_path: Path,
            remote_path: str,
        ) -> str:
            self.assertEqual(config, self.ssh_config)
            self.transport.uploaded_hash = hashlib.sha256(
                Path(local_path).read_bytes()
            ).hexdigest()
            return remote_path

        service = self._service(uploader=uploader)
        inspected = service.upload_local_toml(source)
        attached = service.attach_toml(
            toml_path=inspected["toml_path"],
            tracking_target_id="target_1",
        )

        self.assertEqual(
            inspected["toml_hash"], self.transport.uploaded_hash
        )
        self.assertEqual(attached["status"], "IMPORTED")
        attach_call = self.transport.calls[-1]
        self.assertEqual(attach_call[0], "attach_toml")
        self.assertNotIn(str(source), json.dumps(attach_call[1]))

    def test_local_folder_scan_ignores_hidden_and_symlinked_tomls(self) -> None:
        folder = self.root / "tomls"
        folder.mkdir()
        visible = folder / "visible.toml"
        visible.write_text("value = 1\n", encoding="utf-8")
        (folder / ".hidden.toml").write_text("value = 2\n", encoding="utf-8")
        symlink = folder / "linked.toml"
        try:
            symlink.symlink_to(visible)
        except OSError:
            self.skipTest("symlinks are unavailable")

        self.assertEqual(find_local_tomls(folder), [visible.resolve()])

    def test_existing_data_review_stays_behind_remote_actions(self) -> None:
        service = self._service()

        scanned = service.scan_existing_data()
        reviews = service.list_legacy_reviews()
        reports = service.export_legacy_review_reports()

        self.assertEqual(scanned["orphan_sessions"], 1)
        self.assertEqual(len(reviews["toml_identity_reviews"]), 1)
        self.assertIn("orphan_sessions", reports["reports"])
        self.assertEqual(
            [call[0] for call in self.transport.calls[-3:]],
            [
                "scan_existing_data",
                "list_legacy_reviews",
                "export_legacy_review_reports",
            ],
        )


if __name__ == "__main__":
    unittest.main()
