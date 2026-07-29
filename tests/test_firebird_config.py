"""Tests for canonical Firebird configuration and path boundaries."""

from pathlib import Path
import sys
import tempfile
import unittest


SRC_DIRECTORY = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIRECTORY))

from idtracker_workflow_manager.firebird_config import (
    ConfigurationError,
    FirebirdBackendConfig,
)


class FirebirdConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name).resolve()
        self.video_root = self.root / "videos"
        self.video_root.mkdir()
        self.registry_root = self.root / "registry"
        self.config = FirebirdBackendConfig.from_mapping(
            {
                "registry_root": str(self.registry_root),
                "video_roots": [str(self.video_root)],
            }
        )

    def test_canonical_video_path_accepts_only_allowed_video_files(self) -> None:
        video = self.video_root / "fight.mp4"
        video.touch()

        self.assertEqual(self.config.canonical_video_path(video), video)

        outside = self.root / "outside.mp4"
        outside.touch()
        with self.assertRaisesRegex(ConfigurationError, "outside configured"):
            self.config.canonical_video_path(outside)

        unsupported = self.video_root / "notes.txt"
        unsupported.touch()
        with self.assertRaisesRegex(ConfigurationError, "unsupported"):
            self.config.canonical_video_path(unsupported)

    def test_configuration_rejects_relative_authoritative_paths(self) -> None:
        with self.assertRaisesRegex(ConfigurationError, "must be absolute"):
            FirebirdBackendConfig.from_mapping(
                {
                    "registry_root": "relative/registry",
                    "video_roots": [str(self.video_root)],
                }
            )

    def test_stability_requires_a_positive_number_of_scans(self) -> None:
        for invalid_value in (0, -1, True):
            with self.subTest(invalid_value=invalid_value):
                with self.assertRaisesRegex(
                    ConfigurationError, "required_stable_scans"
                ):
                    FirebirdBackendConfig.from_mapping(
                        {
                            "registry_root": str(self.registry_root),
                            "video_roots": [str(self.video_root)],
                            "required_stable_scans": invalid_value,
                        }
                    )

    def test_existing_data_roots_are_explicit_or_reuse_approved_roots(
        self,
    ) -> None:
        self.assertEqual(
            self.config.existing_data_roots,
            self.config.discovery_roots,
        )
        legacy_root = self.root / "legacy"
        legacy_root.mkdir()
        configured = FirebirdBackendConfig.from_mapping(
            {
                "registry_root": str(self.registry_root),
                "video_roots": [str(self.video_root)],
                "legacy_roots": [str(legacy_root)],
            }
        )
        self.assertEqual(configured.existing_data_roots, (legacy_root,))

    def test_selectable_search_directory_is_limited_to_approved_root(self) -> None:
        search_root = self.root / "search"
        nested = search_root / "day_1"
        nested.mkdir(parents=True)
        configured = FirebirdBackendConfig.from_mapping(
            {
                "registry_root": str(self.registry_root),
                "video_roots": [str(self.video_root)],
                "search_roots": [str(search_root)],
            }
        )
        self.assertEqual(configured.canonical_search_directory(nested), nested)
        with self.assertRaisesRegex(ConfigurationError, "outside configured"):
            configured.canonical_search_directory(self.video_root)

    def test_scheduler_adapter_is_optional_server_owned_absolute_path(
        self,
    ) -> None:
        self.assertIsNone(self.config.idtracker_scheduler_adapter)
        configured = FirebirdBackendConfig.from_mapping(
            {
                "registry_root": str(self.registry_root),
                "video_roots": [str(self.video_root)],
                "idtracker_scheduler_adapter": "/server/admin/adapter",
            }
        )
        self.assertEqual(
            configured.idtracker_scheduler_adapter,
            "/server/admin/adapter",
        )
        with self.assertRaisesRegex(ConfigurationError, "absolute path"):
            FirebirdBackendConfig.from_mapping(
                {
                    "registry_root": str(self.registry_root),
                    "video_roots": [str(self.video_root)],
                    "idtracker_scheduler_adapter": "client-command",
                }
            )


if __name__ == "__main__":
    unittest.main()
