#!/usr/bin/env python3
"""One operator-facing CLI for the isolated R1-R3 vertical slice."""

from __future__ import annotations

import argparse
from datetime import datetime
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
    for key in (
        "r7_database",
        "r7_cli",
        "r7_config",
        "default_test_dataset",
        "default_test_preview_directory",
    ):
        if config.get(key):
            candidate = Path(config[key]).resolve(strict=False)
            if root not in candidate.parents:
                raise ValueError(f"{key} is outside allowed_root")
    return config


def display_text(state: str) -> tuple[str, str]:
    return {
        "READY_FOR_IDTRACKER": (
            "2 of 8 — Ready to run IDtracker",
            "Review setup, then submit",
        ),
        "QUEUED": (
            "3 of 8 — Waiting in the Firebird queue",
            "No action needed",
        ),
        "RUNNING": ("4 of 8 — IDtracker is running", "No action needed"),
        "POSTPROCESSING": (
            "5 of 8 — Creating results and review PDF",
            "No action needed",
        ),
        "READY_FOR_POSTPROCESSING": (
            "5 of 8 — Ready to create analysis results",
            "Run the Python analysis",
        ),
        "READY_FOR_QC": (
            "6 of 8 — Ready for your review",
            "Open the PDF and approve or reject",
        ),
        "APPROVED_AWAITING_INCORPORATION": (
            "7 of 8 — You approved this result",
            "Preview adding it to the data",
        ),
        "REJECTED_NEEDS_CORRECTION": (
            "Needs attention — You rejected this result",
            "Correct the setup and request a rerun",
        ),
        "FAILED_NEEDS_ATTENTION": (
            "Needs attention — Processing failed",
            "Open Details, then request a retry",
        ),
        "RETRY_REQUESTED": (
            "Retry requested",
            "Waiting for the new attempt",
        ),
        "INCORPORATED_IN_TEST_COPY": (
            "8 of 8 — Complete in the test copy",
            "No action needed",
        ),
        "ARTIFACT_HASH_MISMATCH": (
            "STOP — A result file changed",
            "Open Details and investigate",
        ),
    }[state]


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
            default_receipt = (
                Path(config["default_test_preview_directory"])
                / "incorporation_receipt.json"
                if config.get("default_test_preview_directory")
                else None
            )
            if (
                (receipt_path is None or not receipt_path.is_file())
                and default_receipt is not None
                and default_receipt.is_file()
            ):
                candidate = json.loads(
                    default_receipt.read_text(encoding="utf-8")
                )
                if candidate.get("target_id") == target["target_id"]:
                    receipt_path = default_receipt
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
            where, action = display_text(state)
            output.append(
                {
                    "target": target["target_id"],
                    "state": state,
                    "latest_event": event["event_type"],
                    "event_id": event["event_id"],
                    "artifacts_valid": artifacts_valid,
                    "review": str(review),
                    "review_sha256": target["review_sha256"],
                    "where": where,
                    "action": action,
                    "details": {
                        "internal_state": state,
                        "latest_event": event["event_type"],
                        "event_id": event["event_id"],
                        "results_path": str(results),
                        "review_path": str(review),
                        "results_sha256": target["results_sha256"],
                        "review_sha256": target["review_sha256"],
                    },
                    "test_dataset": config.get("default_test_dataset"),
                    "test_preview_directory": config.get(
                        "default_test_preview_directory"
                    ),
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
        output_by_target = {row["target"]: row for row in output}
        known = set(output_by_target)
        if config.get("r7_database") and Path(config["r7_database"]).is_file():
            run_config = json.loads(
                Path(config["r7_config"]).read_text(encoding="utf-8")
            )
            run_connection = sqlite3.connect(config["r7_database"])
            run_connection.row_factory = sqlite3.Row
            try:
                attempts = run_connection.execute(
                    """
                    SELECT a.* FROM attempts AS a
                    JOIN (
                      SELECT target_id, MAX(attempt_number) AS attempt_number
                      FROM attempts GROUP BY target_id
                    ) AS latest USING (target_id, attempt_number)
                    ORDER BY target_id
                    """
                ).fetchall()
            finally:
                run_connection.close()
            attempt_targets = set()
            for attempt in attempts:
                attempt_targets.add(attempt["target_id"])
                if attempt["target_id"] in known:
                    output_by_target[attempt["target_id"]]["details"][
                        "latest_run_attempt"
                    ] = dict(attempt)
                    output_by_target[attempt["target_id"]]["details"][
                        "attempt_id"
                    ] = attempt["attempt_id"]
                    continue
                state = {
                    "FAILED": "FAILED_NEEDS_ATTENTION",
                }.get(attempt["state"], attempt["state"])
                target_config = run_config["targets"].get(
                    attempt["target_id"], {}
                )
                receipt = Path(target_config.get("idtracker_receipt", ""))
                if (
                    state == "RUNNING"
                    and (
                        target_config.get("entry_stage") == "POSTPROCESSING"
                        or (
                            attempt["started_at"]
                            and receipt.is_file()
                            and receipt.stat().st_mtime
                            >= datetime.fromisoformat(
                                attempt["started_at"]
                            ).timestamp()
                        )
                    )
                ):
                    state = "POSTPROCESSING"
                where, action = display_text(state)
                output.append(
                    {
                        "target": attempt["target_id"],
                        "state": state,
                        "where": where,
                        "action": action,
                        "latest_event": state,
                        "event_id": attempt["attempt_number"],
                        "artifacts_valid": True,
                        "review": "",
                        "review_sha256": "",
                        "next": action,
                        "details": {
                            **dict(attempt),
                            "display_phase": state,
                        },
                    }
                )
            configured = run_config["targets"]
            for target_id in configured:
                if target_id in known or target_id in attempt_targets:
                    continue
                entry_stage = configured[target_id].get(
                    "entry_stage", "IDTRACKER"
                )
                state = (
                    "READY_FOR_POSTPROCESSING"
                    if entry_stage == "POSTPROCESSING"
                    else "READY_FOR_IDTRACKER"
                )
                where, action = display_text(state)
                output.append(
                    {
                        "target": target_id,
                        "state": state,
                        "where": where,
                        "action": action,
                        "latest_event": "READY",
                        "event_id": 0,
                        "artifacts_valid": True,
                        "review": "",
                        "review_sha256": "",
                        "next": action,
                        "details": {
                            "internal_state": state,
                            "configuration": "server-owned",
                        },
                    }
                )
        output.sort(key=lambda row: row["target"])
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
    submit_idtracker = commands.add_parser("submit-idtracker")
    submit_idtracker.add_argument("target")
    retry_idtracker = commands.add_parser("retry-idtracker")
    retry_idtracker.add_argument("target")
    run_log = commands.add_parser("run-log")
    run_log.add_argument("target")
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
    elif arguments.command in {
        "submit-idtracker",
        "retry-idtracker",
        "run-log",
    }:
        output = run_json(
            [
                sys.executable,
                config["r7_cli"],
                "--config",
                config["r7_config"],
                {
                    "submit-idtracker": "submit",
                    "retry-idtracker": "retry",
                    "run-log": "log",
                }[arguments.command],
                arguments.target,
            ]
        )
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
