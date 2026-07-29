#!/usr/bin/env python3
"""Validate that every R1 input and output stays inside the isolated test root."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def canonical_inside(path: Path, root: Path, *, require_file: bool) -> Path:
    canonical_root = root.resolve(strict=True)
    canonical = path.resolve(strict=True) if require_file else path.resolve()
    if not canonical.is_relative_to(canonical_root):
        raise ValueError(f"path is outside isolated test root: {canonical}")
    if require_file and not canonical.is_file():
        raise ValueError(f"required file is missing: {canonical}")
    return canonical


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--allowed-root", required=True, type=Path)
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument("--toml", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    arguments = parser.parse_args()

    video = canonical_inside(
        arguments.video, arguments.allowed_root, require_file=True
    )
    toml = canonical_inside(
        arguments.toml, arguments.allowed_root, require_file=True
    )
    output = canonical_inside(
        arguments.output, arguments.allowed_root, require_file=False
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "isolated": True,
                "video": str(video),
                "video_sha256": sha256_path(video),
                "toml": str(toml),
                "toml_sha256": sha256_path(toml),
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
