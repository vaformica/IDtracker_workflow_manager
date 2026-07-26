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
    RemoteIntakeService,
    VideoRegistration,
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
        if action == "list_directory":
            return {"path": None, "entries": []}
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

    def _service(self, downloader=None) -> RemoteIntakeService:
        arguments = {}
        if downloader is not None:
            arguments["downloader"] = downloader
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
        self.assertEqual(layout_position_count("other"), 0)
        with self.assertRaisesRegex(ValueError, "position 1"):
            selected_position_labels([(True, ""), (False, "")])
        with self.assertRaisesRegex(ValueError, "duplicates"):
            selected_position_labels([(True, "b3"), (True, "B3")])
        self.assertEqual(
            selected_position_labels([(True, "b3"), (False, "")]),
            ["B3"],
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


if __name__ == "__main__":
    unittest.main()
