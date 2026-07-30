#!/usr/bin/env python3
"""Recreate the isolated R8 GUI action-test queue."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inside(path: Path, root: Path) -> Path:
    root = root.resolve(strict=True)
    resolved = path.resolve(strict=False)
    if root not in resolved.parents:
        raise ValueError(f"path is outside isolated root: {resolved}")
    return resolved


def run_json(command: list[str]) -> object:
    completed = subprocess.run(
        command, capture_output=True, text=True, check=False
    )
    if completed.returncode:
        raise RuntimeError(completed.stderr.strip() or completed.stdout.strip())
    return json.loads(completed.stdout)


def write_receipt(
    directory: Path,
    target: str,
    results: Path,
    review: Path,
) -> Path:
    receipt = directory / f"{target}.json"
    receipt.write_text(
        json.dumps(
            {
                "target": target,
                "results": str(results),
                "results_sha256": sha256_path(results),
                "review": str(review),
                "review_sha256": sha256_path(review),
                "qc_status": "UNREVIEWED",
                "production_data_incorporated": False,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    arguments = parser.parse_args()
    config = json.loads(
        arguments.config.resolve(strict=True).read_text(encoding="utf-8")
    )
    root = Path(config["allowed_root"]).resolve(strict=True)
    workspace = inside(Path(config["workspace"]), root)
    if (
        workspace.name != "work"
        or workspace.parent.name != "snakemake_r8"
    ):
        raise ValueError(
            "refusing to reset a directory other than snakemake_r8/work"
        )
    if workspace.exists():
        existing_runs = workspace / "runs.sqlite"
        if existing_runs.is_file():
            connection = sqlite3.connect(existing_runs)
            try:
                active = connection.execute(
                    """
                    SELECT COUNT(*) FROM attempts
                    WHERE state IN ('QUEUED', 'RUNNING')
                    """
                ).fetchone()[0]
            except sqlite3.OperationalError:
                active = 0
            finally:
                connection.close()
            if active:
                raise ValueError(
                    "refusing to reset while R8 attempts are queued or running"
                )
        shutil.rmtree(workspace)
    workspace.mkdir(parents=True)
    receipts = workspace / "receipts"
    receipts.mkdir()
    results = Path(config["source_results"]).resolve(strict=True)
    review = Path(config["source_review"]).resolve(strict=True)
    qc_database = workspace / "qc.sqlite"
    run_database = workspace / "runs.sqlite"
    logs = workspace / "logs"
    logs.mkdir()
    base_snakemake = json.loads(
        Path(config["base_snakemake_config"])
        .resolve(strict=True)
        .read_text(encoding="utf-8")
    )
    source_directory = arguments.config.resolve(strict=True).parent
    for target, folder in (
        ("R8_READY_IDTRACKER", "idtracker_target"),
        ("R8_READY_PYTHON_ANALYSIS", "python_target"),
        ("R8_FAILED_IDTRACKER", "failed"),
    ):
        target_config = {
            **base_snakemake,
            "target": target,
            "work_directory": str(workspace / folder),
        }
        (source_directory / f"{folder}.json").write_text(
            json.dumps(target_config, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    python_idtracker = workspace / "python_target" / "idtracker"
    python_idtracker.mkdir(parents=True)
    shutil.copy2(
        Path(config["source_idtracker_receipt"]).resolve(strict=True),
        python_idtracker / "complete.json",
    )

    qc_cli = Path(config["r2_cli"]).resolve(strict=True)
    targets = {
        "R8_READY_FOR_REVIEW": "IMPORTED",
        "R8_REJECTED_NEEDS_RERUN": "REJECTED",
        "R8_APPROVED_TO_ADD": "APPROVED",
        "R8_COMPLETE_TEST_COPY": "APPROVED",
    }
    for target, final_state in targets.items():
        receipt = write_receipt(receipts, target, results, review)
        run_json(
            [
                sys.executable,
                str(qc_cli),
                "--database",
                str(qc_database),
                "import",
                str(receipt),
            ]
        )
        if final_state in {"REJECTED", "APPROVED"}:
            command = [
                sys.executable,
                str(qc_cli),
                "--database",
                str(qc_database),
                "decide",
                target,
                final_state,
            ]
            if final_state == "REJECTED":
                command.extend(
                    ("--reason", "R8 test rejection requiring correction")
                )
            run_json(command)

    r7_config_path = Path(config["r7_config"])
    r7_config = json.loads(
        r7_config_path.resolve(strict=True).read_text(encoding="utf-8")
    )
    r7_config["database"] = str(run_database)
    r7_config["logs_directory"] = str(logs)
    r7_config["qc_database"] = str(qc_database)
    r7_config_path.write_text(
        json.dumps(r7_config, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    run_json(
        [
            sys.executable,
            config["r7_cli"],
            "--config",
            str(r7_config_path),
            "status",
        ]
    )
    failed_log = logs / "r8_failed_attempt.log"
    failed_log.write_text(
        "R8 deliberate test failure\nSLURM job exited before IDtracker output\n",
        encoding="utf-8",
    )
    connection = sqlite3.connect(run_database)
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO attempts (
                  attempt_id, target_id, attempt_number, state, submitted_by,
                  submitted_at, started_at, finished_at, coordinator_pid,
                  log_path, error_message
                ) VALUES (
                  'attempt_r8_deliberate_failure',
                  'R8_FAILED_IDTRACKER', 1, 'FAILED', 'r8-reset',
                  CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP,
                  NULL, ?, 'Deliberate R8 failure for retry-button testing'
                )
                """,
                (str(failed_log),),
            )
    finally:
        connection.close()

    complete_receipt = workspace / "complete_incorporation.json"
    complete_receipt.write_text(
        json.dumps(
            {
                "target_id": "R8_COMPLETE_TEST_COPY",
                "results_sha256": sha256_path(results),
                "review_sha256": sha256_path(review),
                "incorporated": True,
                "production_data": False,
                "test_fixture": True,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    with results.open(newline="", encoding="utf-8") as source:
        fields = next(csv.reader(source))
    copied_dataset = workspace / "copied_scientific_data.csv"
    with copied_dataset.open("w", newline="", encoding="utf-8") as destination:
        csv.writer(destination, lineterminator="\n").writerow(
            ["tracking_target_id", *fields]
        )
    print(
        json.dumps(
            {
                "workspace": str(workspace),
                "qc_database": str(qc_database),
                "run_database": str(run_database),
                "targets": 7,
                "copied_dataset": str(copied_dataset),
                "production_data": False,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
