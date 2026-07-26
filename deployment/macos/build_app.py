#!/usr/bin/env python3
"""Build a self-contained or explicitly development-only macOS app."""

from __future__ import annotations

import argparse
import importlib
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import tempfile


APP_NAME = "IDtracker Workflow Manager"
APP_IDENTIFIER = "edu.swarthmore.idtracker-workflow-manager"
APP_VERSION = "0.7.0"

DEVELOPMENT_INFO_PLIST = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>en</string>
  <key>CFBundleDisplayName</key><string>IDtracker Workflow Manager</string>
  <key>CFBundleExecutable</key><string>IDtrackerWorkflowManager</string>
  <key>CFBundleIdentifier</key><string>edu.swarthmore.idtracker-workflow-manager</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleName</key><string>IDtracker Workflow Manager</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.7.0</string>
  <key>CFBundleVersion</key><string>0.7.0</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
"""

DEVELOPMENT_LAUNCHER = """\
#!/bin/sh
set -eu
APP_RESOURCES="$(CDPATH= cd -- "$(dirname -- "$0")/../Resources" && pwd)"
export PYTHONPATH="$APP_RESOURCES/python"
exec /usr/bin/env python3 -m idtracker_workflow_manager.mac_app
"""


def _source_package(repository_root: Path) -> Path:
    source = repository_root / "src" / "idtracker_workflow_manager"
    if not (source / "mac_app.py").is_file():
        raise ValueError(f"package source not found: {source}")
    return source


def build_development_app(
    repository_root: Path, output_directory: Path
) -> Path:
    """Build a Python-dependent bundle for local development tests."""

    source_package = _source_package(repository_root)
    app = output_directory / f"{APP_NAME}.app"
    if app.exists():
        shutil.rmtree(app)
    macos = app / "Contents" / "MacOS"
    resources = app / "Contents" / "Resources"
    macos.mkdir(parents=True)
    resources.mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_text(
        DEVELOPMENT_INFO_PLIST, encoding="utf-8"
    )
    launcher = macos / "IDtrackerWorkflowManager"
    launcher.write_text(DEVELOPMENT_LAUNCHER, encoding="utf-8")
    launcher.chmod(
        launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    )
    shutil.copytree(
        source_package,
        resources / "python" / "idtracker_workflow_manager",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    return app


def build_release_app(
    repository_root: Path,
    output_directory: Path,
    work_directory: Path,
) -> Path:
    """Build a self-contained app with the pinned mac-build dependency."""

    _source_package(repository_root)
    try:
        pyinstaller_main = importlib.import_module("PyInstaller.__main__")
    except ModuleNotFoundError as error:
        raise RuntimeError(
            "PyInstaller is required for a self-contained release build. "
            "Install deployment/macos/requirements-build.txt in an isolated "
            "build environment."
        ) from error
    output_directory.mkdir(parents=True, exist_ok=True)
    work_directory.mkdir(parents=True, exist_ok=True)
    pyinstaller_config = work_directory / "config"
    pyinstaller_config.mkdir(parents=True, exist_ok=True)
    os.environ["PYINSTALLER_CONFIG_DIR"] = str(pyinstaller_config)
    entrypoint = repository_root / "deployment" / "macos" / "launcher.py"
    with tempfile.TemporaryDirectory(
        prefix="idtracker-macos-release-"
    ) as staging_name:
        staging = Path(staging_name)
        pyinstaller_main.run(
            [
                str(entrypoint),
                "--name",
                APP_NAME,
                "--windowed",
                "--noconfirm",
                "--clean",
                "--distpath",
                str(staging),
                "--workpath",
                str(work_directory / "work"),
                "--specpath",
                str(work_directory / "spec"),
                "--paths",
                str(repository_root / "src"),
                "--osx-bundle-identifier",
                APP_IDENTIFIER,
            ]
        )
        app = staging / f"{APP_NAME}.app"
        plist_path = app / "Contents" / "Info.plist"
        if not plist_path.is_file():
            raise RuntimeError("PyInstaller did not produce the expected .app")
        with plist_path.open("rb") as input_file:
            plist = plistlib.load(input_file)
        plist["CFBundleShortVersionString"] = APP_VERSION
        plist["CFBundleVersion"] = APP_VERSION
        plist["LSMinimumSystemVersion"] = "12.0"
        with plist_path.open("wb") as output_file:
            plistlib.dump(plist, output_file, sort_keys=True)
        cleaned = subprocess.run(
            ["xattr", "-cr", str(app)],
            capture_output=True,
            text=True,
            check=False,
        )
        if cleaned.returncode != 0:
            raise RuntimeError(
                "extended-attribute cleanup failed: "
                + (cleaned.stderr.strip() or "unknown xattr error")
            )
        signed = subprocess.run(
            [
                "codesign",
                "--force",
                "--deep",
                "--sign",
                "-",
                str(app),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if signed.returncode != 0:
            raise RuntimeError(
                "ad-hoc code signing failed: "
                + (signed.stderr.strip() or "unknown codesign error")
            )
        verified = subprocess.run(
            ["codesign", "--verify", "--deep", "--strict", str(app)],
            capture_output=True,
            text=True,
            check=False,
        )
        if verified.returncode != 0:
            raise RuntimeError(
                "ad-hoc signature verification failed: "
                + (verified.stderr.strip() or "unknown codesign error")
            )
        archive = output_directory / f"{APP_NAME}.zip"
        if archive.exists():
            archive.unlink()
        archived = subprocess.run(
            [
                "ditto",
                "-c",
                "-k",
                "--keepParent",
                str(app),
                str(archive),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if archived.returncode != 0:
            raise RuntimeError(
                "application archive failed: "
                + (archived.stderr.strip() or "unknown ditto error")
            )
    stale_app = output_directory / f"{APP_NAME}.app"
    if stale_app.exists():
        shutil.rmtree(stale_app)
    return archive


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path("dist"), help="output directory"
    )
    parser.add_argument(
        "--work-directory",
        type=Path,
        default=Path("build/macos"),
        help="disposable PyInstaller work directory",
    )
    parser.add_argument(
        "--repository-root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
    )
    parser.add_argument(
        "--development",
        action="store_true",
        help="build a Python-dependent test bundle, not a release artifact",
    )
    args = parser.parse_args()
    repository_root = args.repository_root.resolve()
    output = args.output.resolve()
    if args.development:
        app = build_development_app(repository_root, output)
        print(f"{app} (development-only; requires Python and Tkinter)")
    else:
        app = build_release_app(
            repository_root,
            output,
            args.work_directory.resolve(),
        )
        print(
            f"{app} (contains self-contained, ad-hoc signed, "
            "non-notarized .app)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
