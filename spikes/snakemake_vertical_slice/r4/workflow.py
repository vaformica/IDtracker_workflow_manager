#!/usr/bin/env python3
"""One operator-facing CLI for the isolated R1-R3 vertical slice."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_config(path: Path) -> dict[str, Any]:
    config = json.loads(path.read_text(encoding="utf-8"))
    required = {"allowed_root", "qc_database", "r2_cli", "r3_cli"}
    missing = sorted(required - config.keys())
    if missing:
        raise ValueError(f"config is missing: {', '.join(missing)}")
    root = Path(config["allowed_root"]).resolve(strict=True)
    for key in ("qc_database", "r2_cli", "r3_cli"):
        candidate = Path(config[key]).resolve(strict=True)
        if root not in candidate.parents:
            raise ValueError(f"{key} is outside allowed_root")
    return config


def target_statuses(config: dict[str, Any]) -> list[dict[str, Any]]:
    database = Path(config["qc_database"])
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    try:
        targets = connection.execute(
            "SELECT * FROM targets ORDER BY target_id"
        ).fetchall()
        output = []
        for target in targets:
            event = connection.execute(
                """
                SELECT * FROM events WHERE target_id = ?
                ORDER BY event_id DESC LIMIT 1
                """,
                (target["target_id"],),
            ).fetchone()
            results = Path(target["results_path"])
            review = Path(target["review_path"])
            artifacts_valid = (
                results.is_file()
                and review.is_file()
                and sha256_path(results) == target["results_sha256"]
                and sha256_path(review) == target["review_sha256"]
            )
            state = {
                "IMPORTED": "READY_FOR_QC",
                "APPROVED": "APPROVED_AWAITING_INCORPORATION",
                "REJECTED": "REJECTED_NEEDS_CORRECTION",
                "FAILED": "FAILED_NEEDS_ATTENTION",
                "RETRY_REQUESTED": "RETRY_REQUESTED",
            }[event["event_type"]]
            receipt_path = (
                Path(config["incorporation_receipts"].get(target["target_id"], ""))
                if config.get("incorporation_receipts")
                else None
            )
            incorporated = False
            if receipt_path and receipt_path.is_file():
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                incorporated = bool(
                    receipt.get("incorporated")
                    and receipt.get("production_data") is False
                    and receipt.get("target_id") == target["target_id"]
                    and receipt.get("results_sha256")
                    == target["results_sha256"]
                )
            if incorporated:
                state = "INCORPORATED_IN_TEST_COPY"
            if not artifacts_valid:
                state = "ARTIFACT_HASH_MISMATCH"
            output.append(
                {
                    "target": target["target_id"],
                    "state": state,
                    "latest_event": event["event_type"],
                    "event_id": event["event_id"],
                    "artifacts_valid": artifacts_valid,
                    "review": str(review),
                    "review_sha256": target["review_sha256"],
                    "next": {
                        "READY_FOR_QC": "REVIEW_AND_DECIDE",
                        "APPROVED_AWAITING_INCORPORATION": "PREVIEW_INCORPORATION",
                        "REJECTED_NEEDS_CORRECTION": "CORRECT_AND_RETRY",
                        "FAILED_NEEDS_ATTENTION": "INSPECT_AND_RETRY",
                        "RETRY_REQUESTED": "RUN_REQUESTED_STAGE",
                        "INCORPORATED_IN_TEST_COPY": "COMPLETE",
                        "ARTIFACT_HASH_MISMATCH": "STOP_AND_INVESTIGATE",
                    }[state],
                }
            )
        return output
    finally:
        connection.close()


def run_json(command: list[str]) -> Any:
    completed = subprocess.run(
        command, capture_output=True, text=True, check=False
    )
    if completed.returncode:
        raise ValueError(completed.stderr.strip() or completed.stdout.strip())
    return json.loads(completed.stdout)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    decide = commands.add_parser("decide")
    decide.add_argument("target")
    decide.add_argument("decision", choices=("APPROVED", "REJECTED"))
    decide.add_argument("--reason")
    retry = commands.add_parser("retry")
    retry.add_argument("target")
    retry.add_argument("stage")
    retry.add_argument("--reason", required=True)
    preview = commands.add_parser("preview")
    preview.add_argument("target")
    preview.add_argument("--dataset", required=True, type=Path)
    preview.add_argument("--output-directory", required=True, type=Path)
    confirm = commands.add_parser("confirm")
    confirm.add_argument("--preview", required=True, type=Path)
    confirm.add_argument("--confirmation-token", required=True)
    arguments = parser.parse_args()
    config = load_config(arguments.config)
    if arguments.command == "status":
        output = target_statuses(config)
    elif arguments.command == "decide":
        command = [
            sys.executable,
            config["r2_cli"],
            "--database",
            config["qc_database"],
            "decide",
            arguments.target,
            arguments.decision,
        ]
        if arguments.reason:
            command.extend(("--reason", arguments.reason))
        output = run_json(command)
    elif arguments.command == "retry":
        output = run_json(
            [
                sys.executable,
                config["r2_cli"],
                "--database",
                config["qc_database"],
                "retry",
                arguments.target,
                arguments.stage,
                arguments.reason,
            ]
        )
    elif arguments.command == "preview":
        output = run_json(
            [
                sys.executable,
                config["r3_cli"],
                "--allowed-root",
                config["allowed_root"],
                "preview",
                "--qc-database",
                config["qc_database"],
                "--target",
                arguments.target,
                "--dataset",
                str(arguments.dataset),
                "--output-directory",
                str(arguments.output_directory),
            ]
        )
    else:
        output = run_json(
            [
                sys.executable,
                config["r3_cli"],
                "--allowed-root",
                config["allowed_root"],
                "confirm",
                "--preview",
                str(arguments.preview),
                "--confirmation-token",
                arguments.confirmation_token,
            ]
        )
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
