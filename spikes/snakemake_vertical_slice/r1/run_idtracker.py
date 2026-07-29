#!/usr/bin/env python3
"""Run one real IDtracker target with all output forced into the R1 test root."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

from validate_inputs import canonical_inside, sha256_path


TRAJECTORY_NAMES = (
    "trajectories_wo_gaps.npy",
    "trajectories.npy",
    "trajectories_wo_gaps.h5",
    "trajectories.h5",
    "trajectories.csv",
)


def find_session(output_directory: Path) -> tuple[Path, Path]:
    sessions = sorted(
        {
            path.parent.resolve(strict=True)
            for path in output_directory.rglob("session.json")
            if path.is_file() and not path.is_symlink()
        },
        key=str,
    )
    if len(sessions) != 1:
        raise ValueError(
            f"expected exactly one new IDtracker session, found {len(sessions)}"
        )
    for name in TRAJECTORY_NAMES:
        trajectories = sorted(
            path.resolve(strict=True)
            for path in sessions[0].rglob(name)
            if path.is_file() and not path.is_symlink()
        )
        if len(trajectories) == 1:
            return sessions[0], trajectories[0]
        if len(trajectories) > 1:
            raise ValueError(f"multiple trajectory files named {name}")
    raise ValueError("completed IDtracker session has no recognized trajectory")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--allowed-root", required=True, type=Path)
    parser.add_argument("--idtracker", required=True, type=Path)
    parser.add_argument("--target", required=True)
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument("--toml", required=True, type=Path)
    parser.add_argument("--session-output", required=True, type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    arguments = parser.parse_args()

    video = canonical_inside(
        arguments.video, arguments.allowed_root, require_file=True
    )
    toml = canonical_inside(
        arguments.toml, arguments.allowed_root, require_file=True
    )
    output = canonical_inside(
        arguments.session_output, arguments.allowed_root, require_file=False
    )
    receipt = canonical_inside(
        arguments.receipt, arguments.allowed_root, require_file=False
    )
    idtracker = arguments.idtracker.resolve(strict=True)
    if not idtracker.is_file():
        raise ValueError(f"IDtracker executable is missing: {idtracker}")
    output.mkdir(parents=True, exist_ok=False)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    stdout_path = receipt.parent / "idtracker.stdout.log"
    stderr_path = receipt.parent / "idtracker.stderr.log"
    command = [
        str(idtracker),
        "--track",
        "--load",
        str(toml),
        "--video_paths",
        str(video),
        "--output_dir",
        str(output),
        "--name",
        arguments.target,
    ]
    with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open(
        "w", encoding="utf-8"
    ) as stderr:
        completed = subprocess.run(
            command, stdout=stdout, stderr=stderr, check=False
        )
    session, trajectory = find_session(output)
    receipt.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "target": arguments.target,
                "video": str(video),
                "video_sha256": sha256_path(video),
                "toml": str(toml),
                "toml_sha256": sha256_path(toml),
                "session": str(session),
                "trajectory": str(trajectory),
                "trajectory_sha256": sha256_path(trajectory),
                "idtracker_returncode": completed.returncode,
                "stdout_log": str(stdout_path),
                "stderr_log": str(stderr_path),
                "production_inputs_modified": False,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
