"""Tests for the unsigned macOS application bundle builder."""

from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
MACOS_DEPLOYMENT = REPOSITORY_ROOT / "deployment" / "macos"
sys.path.insert(0, str(MACOS_DEPLOYMENT))

from build_app import build_release_app


class MacOSBuildTest(unittest.TestCase):
    def test_builder_creates_runnable_app_bundle_structure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            completed = subprocess.run(
                [
                    sys.executable,
                    str(
                        REPOSITORY_ROOT
                        / "deployment"
                        / "macos"
                        / "build_app.py"
                    ),
                    "--output",
                    temporary_directory,
                    "--development",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            app = (
                Path(temporary_directory)
                / "IDtracker Workflow Manager.app"
            )
            launcher = (
                app / "Contents" / "MacOS" / "IDtrackerWorkflowManager"
            )
            plist_path = app / "Contents" / "Info.plist"
            package = (
                app
                / "Contents"
                / "Resources"
                / "python"
                / "idtracker_workflow_manager"
                / "mac_app.py"
            )
            self.assertTrue(launcher.is_file())
            self.assertTrue(launcher.stat().st_mode & 0o111)
            self.assertTrue(package.is_file())
            with plist_path.open("rb") as input_file:
                plist = plistlib.load(input_file)
            self.assertEqual(plist["CFBundleShortVersionString"], "0.6.0")

    def test_release_builder_fails_clearly_without_build_dependency(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            with mock.patch(
                "build_app.importlib.import_module",
                side_effect=ModuleNotFoundError,
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "PyInstaller is required"
                ):
                    build_release_app(
                        REPOSITORY_ROOT,
                        Path(temporary_directory) / "dist",
                        Path(temporary_directory) / "work",
                    )


if __name__ == "__main__":
    unittest.main()
