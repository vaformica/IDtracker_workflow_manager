#!/usr/bin/env python3
"""Detached, server-owned Snakemake run manager for R7."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid
from typing import Any


SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL,
    attempt_number INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (
      state IN ('QUEUED', 'RUNNING', 'READY_FOR_QC', 'FAILED')
    ),
    submitted_by TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    coordinator_pid INTEGER,
    log_path TEXT NOT NULL,
    error_message TEXT,
    UNIQUE(target_id, attempt_number)
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    return connection


def load_config(path: Path) -> dict[str, Any]:
    config = json.loads(path.resolve(strict=True).read_text(encoding="utf-8"))
    required = {
        "allowed_root",
        "database",
        "logs_directory",
        "snakemake",
        "snakefile",
        "r2_cli",
        "qc_database",
        "targets",
    }
    missing = sorted(required - config.keys())
    if missing:
        raise ValueError(f"config is missing: {', '.join(missing)}")
    root = Path(config["allowed_root"]).resolve(strict=True)
    for key in (
        "database",
        "logs_directory",
        "snakemake",
        "snakefile",
        "r2_cli",
        "qc_database",
    ):
        candidate = Path(config[key]).resolve(strict=False)
        if root not in candidate.parents:
            raise ValueError(f"{key} is outside allowed_root")
    if not isinstance(config["targets"], dict):
        raise ValueError("targets must be an object")
    for target_id, target in config["targets"].items():
        if not isinstance(target_id, str) or not isinstance(target, dict):
            raise ValueError("invalid target configuration")
        for key in (
            "snakemake_config",
            "working_directory",
            "idtracker_receipt",
            "qc_receipt",
        ):
            candidate = Path(target[key]).resolve(strict=False)
            if root not in candidate.parents:
                raise ValueError(f"target {target_id} {key} is outside allowed_root")
    return config


def submit(config_path: Path, target_id: str, operator: str) -> dict[str, Any]:
    config_path = config_path.resolve(strict=True)
    config = load_config(config_path)
    if target_id not in config["targets"]:
        raise ValueError(f"target is not server-configured: {target_id}")
    database = Path(config["database"])
    logs = Path(config["logs_directory"])
    logs.mkdir(parents=True, exist_ok=True)
    connection = connect(database)
    try:
        latest = connection.execute(
            """
            SELECT * FROM attempts WHERE target_id = ?
            ORDER BY attempt_number DESC LIMIT 1
            """,
            (target_id,),
        ).fetchone()
        if latest and latest["state"] in {"QUEUED", "RUNNING", "READY_FOR_QC"}:
            raise ValueError(f"target already has state {latest['state']}")
        attempt_number = 1 if latest is None else latest["attempt_number"] + 1
        attempt_id = f"attempt_{uuid.uuid4().hex}"
        log_path = logs / f"{attempt_id}.log"
        with connection:
            connection.execute(
                """
                INSERT INTO attempts (
                  attempt_id, target_id, attempt_number, state,
                  submitted_by, submitted_at, log_path
                ) VALUES (?, ?, ?, 'QUEUED', ?, ?, ?)
                """,
                (
                    attempt_id,
                    target_id,
                    attempt_number,
                    operator,
                    utc_now(),
                    str(log_path),
                ),
            )
        with log_path.open("ab", buffering=0) as log:
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--config",
                    str(config_path),
                    "_worker",
                    attempt_id,
                ],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        with connection:
            connection.execute(
                "UPDATE attempts SET coordinator_pid = ? WHERE attempt_id = ?",
                (process.pid, attempt_id),
            )
        return get_attempt(database, attempt_id)
    finally:
        connection.close()


def get_attempt(database: Path, attempt_id: str) -> dict[str, Any]:
    connection = connect(database)
    try:
        row = connection.execute(
            "SELECT * FROM attempts WHERE attempt_id = ?", (attempt_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown attempt: {attempt_id}")
        return dict(row)
    finally:
        connection.close()


def list_attempts(database: Path) -> list[dict[str, Any]]:
    connection = connect(database)
    try:
        rows = connection.execute(
            """
            SELECT a.* FROM attempts AS a
            JOIN (
              SELECT target_id, MAX(attempt_number) AS attempt_number
              FROM attempts GROUP BY target_id
            ) AS latest USING (target_id, attempt_number)
            ORDER BY target_id
            """
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def latest_log(database: Path, target_id: str, limit: int = 200) -> dict[str, Any]:
    connection = connect(database)
    try:
        attempt = connection.execute(
            """
            SELECT * FROM attempts WHERE target_id = ?
            ORDER BY attempt_number DESC LIMIT 1
            """,
            (target_id,),
        ).fetchone()
        if attempt is None:
            raise ValueError(f"target has no attempt: {target_id}")
    finally:
        connection.close()
    path = Path(attempt["log_path"]).resolve(strict=True)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return {
        "target": target_id,
        "attempt_id": attempt["attempt_id"],
        "log_path": str(path),
        "last_lines": lines[-limit:],
    }


def worker(config_path: Path, attempt_id: str) -> int:
    config = load_config(config_path)
    database = Path(config["database"])
    attempt = get_attempt(database, attempt_id)
    target = config["targets"][attempt["target_id"]]
    connection = connect(database)
    try:
        with connection:
            connection.execute(
                """
                UPDATE attempts SET state = 'RUNNING', started_at = ?
                WHERE attempt_id = ?
                """,
                (utc_now(), attempt_id),
            )
    finally:
        connection.close()

    command = [
        config["snakemake"],
        "--snakefile",
        config["snakefile"],
        "--configfile",
        target["snakemake_config"],
        "--executor",
        "slurm",
        "--jobs",
        str(config.get("jobs", 2)),
        "--cores",
        str(config.get("cores", 4)),
        "--rerun-incomplete",
        "--latency-wait",
        str(config.get("latency_wait", 60)),
        "--show-failed-logs",
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=target["working_directory"],
            text=True,
            check=False,
        )
        if completed.returncode:
            raise RuntimeError(
                f"Snakemake exited with code {completed.returncode}"
            )
        receipt = Path(target["qc_receipt"]).resolve(strict=True)
        imported = subprocess.run(
            [
                sys.executable,
                config["r2_cli"],
                "--database",
                config["qc_database"],
                "import",
                str(receipt),
            ],
            text=True,
            check=False,
        )
        if imported.returncode:
            raise RuntimeError(
                f"QC receipt import exited with code {imported.returncode}"
            )
    except Exception as error:
        state = "FAILED"
        error_message = str(error) or type(error).__name__
        exit_code = 1
    else:
        state = "READY_FOR_QC"
        error_message = None
        exit_code = 0
    connection = connect(database)
    try:
        with connection:
            connection.execute(
                """
                UPDATE attempts SET state = ?, finished_at = ?,
                  error_message = ? WHERE attempt_id = ?
                """,
                (state, utc_now(), error_message, attempt_id),
            )
    finally:
        connection.close()
    return exit_code


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    submit_parser = commands.add_parser("submit")
    submit_parser.add_argument("target")
    retry_parser = commands.add_parser("retry")
    retry_parser.add_argument("target")
    commands.add_parser("status")
    log_parser = commands.add_parser("log")
    log_parser.add_argument("target")
    worker_parser = commands.add_parser("_worker")
    worker_parser.add_argument("attempt")
    arguments = parser.parse_args()
    config = load_config(arguments.config)
    if arguments.command in {"submit", "retry"}:
        output = submit(arguments.config, arguments.target, getpass.getuser())
    elif arguments.command == "status":
        output = list_attempts(Path(config["database"]))
    elif arguments.command == "log":
        output = latest_log(Path(config["database"]), arguments.target)
    else:
        return worker(arguments.config, arguments.attempt)
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
