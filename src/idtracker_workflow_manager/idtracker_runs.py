"""Authoritative IDtracker attempt history and narrow scheduler adapter."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from typing import Any, Callable
import uuid

from .registry import connect_database, initialize_database
from .toml_workflow import initialize_toml_schema, sha256_path


RUN_STATES = frozenset(
    {
        "PREPARING",
        "QUEUED",
        "RUNNING",
        "COMPLETE",
        "FAILED",
        "STALLED",
        "CANCELLED",
        "NEEDS_RETOML",
    }
)
RETRYABLE_RUN_STATES = frozenset(
    {"FAILED", "STALLED", "CANCELLED", "NEEDS_RETOML"}
)
ATTENTION_RUN_STATES = frozenset(
    {"FAILED", "STALLED", "CANCELLED", "NEEDS_RETOML"}
)
TERMINAL_RUN_STATES = frozenset(
    {"COMPLETE", "FAILED", "CANCELLED", "NEEDS_RETOML"}
)
_ALLOWED_TRANSITIONS = {
    "PREPARING": {"QUEUED", "FAILED", "STALLED", "CANCELLED"},
    "QUEUED": {"RUNNING", "COMPLETE", "FAILED", "STALLED", "CANCELLED"},
    "RUNNING": {"COMPLETE", "FAILED", "STALLED", "CANCELLED", "NEEDS_RETOML"},
    "STALLED": {"RUNNING", "FAILED", "CANCELLED", "NEEDS_RETOML"},
    "COMPLETE": {"NEEDS_RETOML"},
}

IDTRACKER_RUN_EXPORT_COLUMNS = (
    "idtracker_run_id",
    "tracking_target_id",
    "toml_version_id",
    "attempt_number",
    "retry_of_idtracker_run_id",
    "prefect_flow_run_id",
    "session_path",
    "submission_manifest_path",
    "scheduler_job_id",
    "run_state",
    "submitted_at",
    "started_at",
    "completed_at",
    "last_observed_at",
    "stdout_log_path",
    "stderr_log_path",
    "error_message",
    "created_at",
    "created_by",
    "updated_at",
    "updated_by",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS idtracker_runs (
    idtracker_run_id TEXT PRIMARY KEY,
    tracking_target_id TEXT NOT NULL,
    toml_version_id TEXT NOT NULL,
    attempt_number INTEGER NOT NULL,
    retry_of_idtracker_run_id TEXT,
    prefect_flow_run_id TEXT,
    session_path TEXT NOT NULL UNIQUE,
    submission_manifest_path TEXT NOT NULL UNIQUE,
    scheduler_job_id TEXT,
    run_state TEXT NOT NULL CHECK (
        run_state IN (
            'PREPARING', 'QUEUED', 'RUNNING', 'COMPLETE', 'FAILED',
            'STALLED', 'CANCELLED', 'NEEDS_RETOML'
        )
    ),
    submitted_at TEXT,
    started_at TEXT,
    completed_at TEXT,
    last_observed_at TEXT NOT NULL,
    stdout_log_path TEXT NOT NULL,
    stderr_log_path TEXT NOT NULL,
    error_message TEXT,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    FOREIGN KEY (tracking_target_id)
        REFERENCES tracking_targets(tracking_target_id),
    FOREIGN KEY (toml_version_id)
        REFERENCES toml_versions(toml_version_id),
    FOREIGN KEY (retry_of_idtracker_run_id)
        REFERENCES idtracker_runs(idtracker_run_id),
    UNIQUE (tracking_target_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS idtracker_run_state_history (
    idtracker_run_state_event_id TEXT PRIMARY KEY,
    idtracker_run_id TEXT NOT NULL,
    previous_state TEXT,
    new_state TEXT NOT NULL,
    reason TEXT NOT NULL,
    prefect_flow_run_id TEXT,
    scheduler_job_id TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    FOREIGN KEY (idtracker_run_id)
        REFERENCES idtracker_runs(idtracker_run_id)
);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def initialize_idtracker_run_schema(database_path: str | Path) -> None:
    """Create Stage 12 tables without changing prior scientific records."""

    initialize_database(database_path)
    initialize_toml_schema(database_path)
    with connect_database(database_path) as connection:
        connection.executescript(_SCHEMA)


def _row(
    database_path: str | Path, idtracker_run_id: str
) -> sqlite3.Row:
    with connect_database(database_path) as connection:
        run = connection.execute(
            "SELECT * FROM idtracker_runs WHERE idtracker_run_id = ?",
            (idtracker_run_id,),
        ).fetchone()
    if run is None:
        raise ValueError(f"unknown idtracker_run_id: {idtracker_run_id}")
    return run


def get_idtracker_run(
    database_path: str | Path, idtracker_run_id: str
) -> dict[str, Any]:
    initialize_idtracker_run_schema(database_path)
    return dict(_row(database_path, idtracker_run_id))


def list_idtracker_runs(
    database_path: str | Path,
    *,
    tracking_target_id: str | None = None,
) -> list[dict[str, Any]]:
    initialize_idtracker_run_schema(database_path)
    query = "SELECT * FROM idtracker_runs"
    parameters: tuple[str, ...] = ()
    if tracking_target_id is not None:
        query += " WHERE tracking_target_id = ?"
        parameters = (tracking_target_id,)
    query += " ORDER BY tracking_target_id, attempt_number"
    with connect_database(database_path) as connection:
        rows = connection.execute(query, parameters).fetchall()
    return [dict(row) for row in rows]


def export_idtracker_runs_csv(
    database_path: str | Path, output_path: str | Path
) -> Path:
    """Export the complete attempt ledger as a report, never as authority."""

    rows = list_idtracker_runs(database_path)
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8", newline="") as output_file:
        writer = csv.DictWriter(
            output_file, fieldnames=IDTRACKER_RUN_EXPORT_COLUMNS
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    column: row.get(column)
                    for column in IDTRACKER_RUN_EXPORT_COLUMNS
                }
            )
    return destination


def _write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=False)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_idtracker_run(
    database_path: str | Path,
    *,
    tracking_target_id: str,
    runs_directory: str | Path,
    created_by: str,
    retry_of_idtracker_run_id: str | None = None,
) -> dict[str, Any]:
    """Create one immutable attempt from the explicitly current TOML."""

    target_id = tracking_target_id.strip()
    operator = created_by.strip()
    if not target_id:
        raise ValueError("tracking_target_id must not be empty")
    if not operator:
        raise ValueError("created_by must not be empty")
    run_root = Path(runs_directory)
    if not run_root.is_absolute():
        raise ValueError("runs_directory must be absolute")
    initialize_idtracker_run_schema(database_path)

    with connect_database(database_path) as connection:
        target = connection.execute(
            """
            SELECT t.*, v.registration_status, tv.toml_version_id,
                   tv.toml_registry_path, tv.toml_hash, tv.is_current,
                   tv.toml_manual_review_status
            FROM tracking_targets AS t
            JOIN videos AS v ON v.video_id = t.video_id
            LEFT JOIN toml_versions AS tv
              ON tv.toml_version_id = t.current_toml_version_id
            WHERE t.tracking_target_id = ?
            """,
            (target_id,),
        ).fetchone()
        if target is None:
            raise ValueError(f"unknown tracking_target_id: {target_id}")
        if (
            target["target_status"] == "VOIDED"
            or target["registration_status"] != "REGISTERED"
        ):
            raise ValueError("IDtracker launch requires an active registered target")
        if target["toml_version_id"] is None or target["is_current"] != 1:
            raise ValueError("IDtracker launch requires a current TOML")
        if target["toml_manual_review_status"] not in {
            "MANUALLY_ATTACHED",
            "MANUALLY_APPROVED",
        }:
            raise ValueError(
                "IDtracker launch requires a manually approved current TOML"
            )
        active = connection.execute(
            """
            SELECT idtracker_run_id FROM idtracker_runs
            WHERE tracking_target_id = ? AND toml_version_id = ?
              AND run_state IN ('PREPARING', 'QUEUED', 'RUNNING')
            """,
            (target_id, target["toml_version_id"]),
        ).fetchone()
        if active is not None:
            raise ValueError(
                "an active IDtracker attempt already exists for this target "
                f"and TOML: {active['idtracker_run_id']}"
            )
        retry_of: sqlite3.Row | None = None
        if retry_of_idtracker_run_id is not None:
            retry_of = connection.execute(
                "SELECT * FROM idtracker_runs WHERE idtracker_run_id = ?",
                (retry_of_idtracker_run_id,),
            ).fetchone()
            if retry_of is None:
                raise ValueError(
                    f"unknown retry_of_idtracker_run_id: "
                    f"{retry_of_idtracker_run_id}"
                )
            if retry_of["tracking_target_id"] != target_id:
                raise ValueError("retry source belongs to a different target")
            if retry_of["run_state"] not in RETRYABLE_RUN_STATES:
                raise ValueError(
                    "only failed, stalled, cancelled, or needs-re-TOML "
                    "attempts can be retried"
                )
        elif connection.execute(
            "SELECT 1 FROM idtracker_runs WHERE tracking_target_id = ?",
            (target_id,),
        ).fetchone() is not None:
            raise ValueError(
                "this target already has IDtracker history; use explicit retry"
            )
        attempt_number = connection.execute(
            """
            SELECT COALESCE(MAX(attempt_number), 0) + 1
            FROM idtracker_runs WHERE tracking_target_id = ?
            """,
            (target_id,),
        ).fetchone()[0]

    toml_path = Path(target["toml_registry_path"])
    if not toml_path.is_file() or toml_path.is_symlink():
        raise ValueError("current registry TOML is missing or unsafe")
    if sha256_path(toml_path) != target["toml_hash"]:
        raise ValueError("current registry TOML hash does not match the registry")

    timestamp = _utc_now()
    run_id = f"idrun_{uuid.uuid4().hex}"
    session_path = run_root / target_id / run_id
    manifest_path = session_path / "submission_manifest.json"
    stdout_path = session_path / "scheduler.stdout.log"
    stderr_path = session_path / "scheduler.stderr.log"
    manifest = {
        "schema_version": 1,
        "idtracker_run_id": run_id,
        "tracking_target_id": target_id,
        "toml_version_id": target["toml_version_id"],
        "toml_path": str(toml_path),
        "toml_hash": target["toml_hash"],
        "video_path": target["video_path"],
        "video_filename": target["video_filename"],
        "cell_label": target["cell_label"],
        "analysis_type": target["analysis_type"],
        "session_path": str(session_path),
        "stdout_log_path": str(stdout_path),
        "stderr_log_path": str(stderr_path),
        "created_at": timestamp,
        "created_by": operator,
    }
    _write_manifest(manifest_path, manifest)
    try:
        with connect_database(database_path) as connection:
            connection.execute(
                """
                INSERT INTO idtracker_runs (
                    idtracker_run_id, tracking_target_id, toml_version_id,
                    attempt_number, retry_of_idtracker_run_id, session_path,
                    submission_manifest_path, run_state, last_observed_at,
                    stdout_log_path, stderr_log_path, created_at, created_by,
                    updated_at, updated_by
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'PREPARING', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    target_id,
                    target["toml_version_id"],
                    attempt_number,
                    retry_of_idtracker_run_id,
                    str(session_path),
                    str(manifest_path),
                    timestamp,
                    str(stdout_path),
                    str(stderr_path),
                    timestamp,
                    operator,
                    timestamp,
                    operator,
                ),
            )
            connection.execute(
                """
                INSERT INTO idtracker_run_state_history (
                    idtracker_run_state_event_id, idtracker_run_id,
                    previous_state, new_state, reason, created_at, created_by
                )
                VALUES (?, ?, NULL, 'PREPARING', ?, ?, ?)
                """,
                (
                    f"idrun_state_{uuid.uuid4().hex}",
                    run_id,
                    "immutable submission manifest prepared",
                    timestamp,
                    operator,
                ),
            )
            connection.execute(
                """
                UPDATE tracking_targets
                SET current_idtracker_run_id = ?, updated_at = ?
                WHERE tracking_target_id = ?
                """,
                (run_id, timestamp, target_id),
            )
    except Exception:
        manifest_path.unlink(missing_ok=True)
        session_path.rmdir()
        target_directory = session_path.parent
        if target_directory.is_dir() and not any(target_directory.iterdir()):
            target_directory.rmdir()
        raise
    return get_idtracker_run(database_path, run_id)


def transition_idtracker_run(
    database_path: str | Path,
    idtracker_run_id: str,
    *,
    new_state: str,
    reason: str,
    updated_by: str,
    prefect_flow_run_id: str | None = None,
    scheduler_job_id: str | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    """Append one validated state transition and update the current snapshot."""

    state = new_state.strip().upper()
    if state not in RUN_STATES:
        raise ValueError(f"unsupported IDtracker run state: {new_state}")
    if not reason.strip() or not updated_by.strip():
        raise ValueError("reason and updated_by must not be empty")
    initialize_idtracker_run_schema(database_path)
    timestamp = _utc_now()
    with connect_database(database_path) as connection:
        current = connection.execute(
            "SELECT * FROM idtracker_runs WHERE idtracker_run_id = ?",
            (idtracker_run_id,),
        ).fetchone()
        if current is None:
            raise ValueError(f"unknown idtracker_run_id: {idtracker_run_id}")
        previous = current["run_state"]
        if state != previous and state not in _ALLOWED_TRANSITIONS.get(
            previous, set()
        ):
            raise ValueError(
                f"invalid IDtracker run transition: {previous} -> {state}"
            )
        flow_id = prefect_flow_run_id or current["prefect_flow_run_id"]
        job_id = scheduler_job_id or current["scheduler_job_id"]
        submitted_at = current["submitted_at"]
        started_at = current["started_at"]
        completed_at = current["completed_at"]
        if state == "QUEUED" and submitted_at is None:
            submitted_at = timestamp
        if state == "RUNNING" and started_at is None:
            started_at = timestamp
        if state in TERMINAL_RUN_STATES:
            completed_at = completed_at or timestamp
        connection.execute(
            """
            UPDATE idtracker_runs
            SET run_state = ?, prefect_flow_run_id = ?,
                scheduler_job_id = ?, submitted_at = ?, started_at = ?,
                completed_at = ?, last_observed_at = ?, error_message = ?,
                updated_at = ?, updated_by = ?
            WHERE idtracker_run_id = ?
            """,
            (
                state,
                flow_id,
                job_id,
                submitted_at,
                started_at,
                completed_at,
                timestamp,
                error_message,
                timestamp,
                updated_by.strip(),
                idtracker_run_id,
            ),
        )
        connection.execute(
            """
            INSERT INTO idtracker_run_state_history (
                idtracker_run_state_event_id, idtracker_run_id,
                previous_state, new_state, reason, prefect_flow_run_id,
                scheduler_job_id, error_message, created_at, created_by
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"idrun_state_{uuid.uuid4().hex}",
                idtracker_run_id,
                previous,
                state,
                reason.strip(),
                flow_id,
                job_id,
                error_message,
                timestamp,
                updated_by.strip(),
            ),
        )
    return get_idtracker_run(database_path, idtracker_run_id)


def _adapter_command(
    adapter_executable: str | None,
    operation: str,
    run: dict[str, Any],
) -> list[str]:
    if not adapter_executable:
        raise ValueError(
            "Firebird has no administrator-configured IDtracker scheduler adapter"
        )
    if operation not in {"submit", "status", "cancel"}:
        raise ValueError(f"unsupported scheduler adapter operation: {operation}")
    command = [
        adapter_executable,
        operation,
        "--manifest",
        run["submission_manifest_path"],
    ]
    if operation != "submit":
        if not run["scheduler_job_id"]:
            raise ValueError("run has no scheduler_job_id")
        command.extend(["--scheduler-job-id", run["scheduler_job_id"]])
    return command


def call_scheduler_adapter(
    adapter_executable: str | None,
    operation: str,
    run: dict[str, Any],
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    """Call only the fixed server-owned adapter contract and parse its JSON."""

    command = _adapter_command(adapter_executable, operation, run)
    try:
        completed = runner(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError(
            f"IDtracker scheduler adapter {operation} timed out; scheduler "
            "outcome may be uncertain"
        ) from error
    log_header = f"\n[{_utc_now()}] adapter operation={operation}\n"
    with Path(run["stdout_log_path"]).open(
        "a", encoding="utf-8"
    ) as output_log:
        output_log.write(log_header)
        output_log.write(completed.stdout or "")
    with Path(run["stderr_log_path"]).open(
        "a", encoding="utf-8"
    ) as error_log:
        error_log.write(log_header)
        error_log.write(completed.stderr or "")
    if completed.returncode != 0:
        raise ValueError(
            f"IDtracker scheduler adapter {operation} failed with exit "
            f"{completed.returncode}; see {run['stderr_log_path']}"
        )
    try:
        response = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise ValueError(
            f"IDtracker scheduler adapter {operation} returned invalid JSON"
        ) from error
    if not isinstance(response, dict):
        raise ValueError("IDtracker scheduler adapter response must be an object")
    if operation == "submit":
        job_id = response.get("scheduler_job_id")
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError(
                "IDtracker scheduler submit response omitted scheduler_job_id"
            )
        return {"scheduler_job_id": job_id.strip(), "run_state": "QUEUED"}
    state = response.get("run_state")
    if not isinstance(state, str) or state.upper() not in RUN_STATES:
        raise ValueError(
            "IDtracker scheduler status response has invalid run_state"
        )
    result = {"run_state": state.upper()}
    message = response.get("error_message")
    if message is not None:
        if not isinstance(message, str):
            raise ValueError("scheduler error_message must be a string or null")
        result["error_message"] = message
    return result
