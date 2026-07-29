#!/usr/bin/env python3
"""State-file scheduler adapter for isolated Stage 12 testing only."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


def _write_json(path: Path, value: dict[str, str | None]) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("submit", "status", "cancel"))
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--scheduler-job-id")
    arguments = parser.parse_args()

    manifest_path = Path(arguments.manifest).resolve(strict=True)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    session_path = Path(manifest["session_path"]).resolve(strict=True)
    if manifest_path.parent != session_path:
        raise ValueError("manifest is not inside its declared session path")
    state_path = session_path / "fake_scheduler_state.json"
    job_id = f"fake-{manifest['idtracker_run_id']}"

    if arguments.operation == "submit":
        if arguments.scheduler_job_id is not None:
            raise ValueError("submit must not supply scheduler_job_id")
        _write_json(
            state_path,
            {
                "scheduler_job_id": job_id,
                "run_state": "QUEUED",
                "error_message": None,
            },
        )
        print(json.dumps({"scheduler_job_id": job_id}))
        return 0

    if arguments.scheduler_job_id != job_id:
        raise ValueError("scheduler_job_id does not match the manifest")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if arguments.operation == "cancel":
        state["run_state"] = "CANCELLED"
        _write_json(state_path, state)
    print(
        json.dumps(
            {
                "run_state": state["run_state"],
                "error_message": state.get("error_message"),
            }
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2)
