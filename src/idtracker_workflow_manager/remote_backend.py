"""Versioned JSON command-line backend intended to run on Firebird."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sqlite3
import subprocess
import sys
from typing import Any, Callable
import uuid

from .discovery import (
    initialize_discovery_schema,
    list_discoveries,
    mark_video_discovery_registered,
    mark_video_discovery_unregistered,
    mark_toml_discovery_attached,
    scan_discovery_roots,
)
from .firebird_config import ConfigurationError, FirebirdBackendConfig
from .idtracker_runs import (
    ATTENTION_RUN_STATES,
    call_scheduler_adapter,
    export_idtracker_runs_csv,
    get_idtracker_run,
    list_idtracker_runs,
    prepare_idtracker_run,
    transition_idtracker_run,
)
from .locking import RegistryFileLock, RegistryLockTimeout
from .prefect_spike import (
    prefect_environment_status,
    run_prefect_submission_flow,
)
from .legacy_import import (
    export_legacy_review_reports,
    list_duplicate_candidates,
    list_orphan_sessions,
    list_toml_identity_reviews,
    scan_existing_data,
)
from .registry import (
    connect_database,
    create_tracking_targets_idempotent,
    export_tracking_targets_csv,
    export_videos_csv,
    generate_video_id,
    initialize_database,
    list_tracking_targets,
    record_still_failure,
    record_still_success,
    restore_tracking_targets,
    unregister_video,
    upsert_video,
    void_tracking_targets,
)
from .stills import StillGenerationError, generate_still_png
from .toml_workflow import (
    import_toml_version,
    initialize_toml_schema,
    list_toml_versions,
    sha256_path,
    suggest_target_matches,
)


PROTOCOL_VERSION = 1
BACKEND_NAME = "idtracker-workflow-firebird"
_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")
_CELL_SUFFIX = re.compile(r"(?:^|[_-])(?P<cell>[A-D][1-5])(?:[_-]|$)", re.IGNORECASE)
_DATE_TOKEN = re.compile(r"(?<!\d)(20\d{6})(?!\d)")


class ProtocolError(ValueError):
    """Raised for malformed or incompatible remote requests."""


def authenticated_unix_user() -> str:
    """Return the OS account owning the current Firebird-side process."""

    return pwd.getpwuid(os.getuid()).pw_name


def sha256_file(path: str | Path) -> str:
    """Return the SHA-256 digest for a file without loading it into memory."""

    digest = hashlib.sha256()
    with Path(path).open("rb") as input_file:
        for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class FirebirdBackend:
    """Authoritative registry operations executed on Firebird."""

    def __init__(
        self,
        config: FirebirdBackendConfig,
        *,
        user_provider: Callable[[], str] = authenticated_unix_user,
        still_runner: Callable[..., subprocess.CompletedProcess[str]] = (
            subprocess.run
        ),
        idtracker_runner: Callable[
            ..., subprocess.CompletedProcess[str]
        ] = subprocess.run,
        orchestration_submitter: Callable[
            [str, Callable[[], dict[str, Any]]], dict[str, Any]
        ] = run_prefect_submission_flow,
        lock_timeout_seconds: float = 30.0,
    ) -> None:
        self.config = config
        self.user_provider = user_provider
        self.still_runner = still_runner
        self.idtracker_runner = idtracker_runner
        self.orchestration_submitter = orchestration_submitter
        self.lock_timeout_seconds = lock_timeout_seconds

    def _lock(self) -> RegistryFileLock:
        return RegistryFileLock(
            self.config.lock_path,
            timeout_seconds=self.lock_timeout_seconds,
        )

    def _audit(
        self,
        *,
        action: str,
        details: dict[str, Any],
        authenticated_user: str,
    ) -> None:
        log_path = (
            self.config.registry_root
            / "logs"
            / "remote_mutations.jsonl"
        )
        log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "occurred_at": _utc_now(),
            "authenticated_user": authenticated_user,
            "action": action,
            "details": details,
        }
        with log_path.open("a", encoding="utf-8") as log_file:
            log_file.write(json.dumps(entry, sort_keys=True) + "\n")

    def health(self) -> dict[str, Any]:
        """Return protocol and configuration information without writing files."""

        return {
            "backend": BACKEND_NAME,
            "protocol_version": PROTOCOL_VERSION,
            "authenticated_user": self.user_provider(),
            "registry_root": str(self.config.registry_root),
            "database_exists": self.config.database_path.is_file(),
            "video_roots": [str(root) for root in self.config.video_roots],
            "toml_roots": [str(root) for root in self.config.toml_roots],
            "search_roots": [
                str(root) for root in self.config.selectable_search_roots
            ],
            "legacy_roots": [
                str(root) for root in self.config.existing_data_roots
            ],
        }

    def orchestration_status(self) -> dict[str, Any]:
        """Report optional Firebird orchestration support without starting it."""

        return {
            **prefect_environment_status(),
            "scheduler_adapter_configured": bool(
                self.config.idtracker_scheduler_adapter
            ),
        }

    def list_directory(self, remote_path: str | None = None) -> dict[str, Any]:
        """List allowed server-side directories and video files."""

        if remote_path is None:
            return {
                "path": None,
                "entries": [
                    {
                        "name": root.name,
                        "path": str(root),
                        "kind": "root",
                    }
                    for root in self.config.video_roots
                ],
            }

        directory = self.config.canonical_video_path(
            remote_path,
            must_exist=True,
            require_file=False,
        )
        if not directory.is_dir():
            raise ConfigurationError(f"path is not a directory: {directory}")

        entries: list[dict[str, str]] = []
        for child in directory.iterdir():
            try:
                canonical_child = self.config.canonical_video_path(
                    child,
                    must_exist=True,
                    require_file=False,
                )
            except ConfigurationError:
                continue
            if canonical_child.is_dir():
                kind = "directory"
            elif (
                canonical_child.is_file()
                and canonical_child.suffix.lower()
                in self.config.video_extensions
            ):
                kind = "video"
            else:
                continue
            entries.append(
                {
                    "name": canonical_child.name,
                    "path": str(canonical_child),
                    "kind": kind,
                }
            )
        entries.sort(
            key=lambda entry: (
                entry["kind"] not in {"root", "directory"},
                entry["name"].casefold(),
            )
        )
        return {"path": str(directory), "entries": entries}

    def list_search_directory(self, remote_path: str | None = None) -> dict[str, Any]:
        """Browse only administrator-approved operator search folders."""

        if remote_path is None:
            return {
                "path": None,
                "entries": [
                    {"name": root.name, "path": str(root), "kind": "root"}
                    for root in self.config.selectable_search_roots
                    if root.is_dir()
                ],
            }
        directory = self.config.canonical_search_directory(remote_path)
        entries = []
        for child in directory.iterdir():
            if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
                continue
            try:
                allowed = self.config.canonical_search_directory(child)
            except ConfigurationError:
                continue
            entries.append(
                {"name": allowed.name, "path": str(allowed), "kind": "directory"}
            )
        entries.sort(key=lambda entry: entry["name"].casefold())
        return {"path": str(directory), "entries": entries}

    def _browser_video_rows(self, directory: Path) -> list[dict[str, Any]]:
        """Return direct MP4 children with human-facing setup state only."""

        registered: dict[str, dict[str, Any]] = {}
        targets_by_video: dict[str, list[dict[str, Any]]] = {}
        toml_target_ids: set[str] = set()
        if self.config.database_path.is_file():
            with self._lock(), connect_database(self.config.database_path) as connection:
                registered = {
                    row["video_path"]: dict(row)
                    for row in connection.execute(
                        "SELECT * FROM videos WHERE registration_status = 'REGISTERED'"
                    ).fetchall()
                }
                for row in connection.execute(
                    "SELECT * FROM tracking_targets WHERE target_status != 'VOIDED'"
                ).fetchall():
                    targets_by_video.setdefault(row["video_id"], []).append(dict(row))
                toml_target_ids = {
                    row["tracking_target_id"]
                    for row in connection.execute(
                        "SELECT tracking_target_id FROM toml_versions WHERE is_current = 1"
                    ).fetchall()
                }

        rows: list[dict[str, Any]] = []
        for child in directory.iterdir():
            if child.name.startswith(".") or child.is_symlink() or not child.is_file():
                continue
            try:
                video_path = self.config.canonical_video_path(child)
            except ConfigurationError:
                continue
            record = registered.get(str(video_path))
            active_targets = targets_by_video.get(record["video_id"], []) if record else []
            attached_count = sum(
                target["tracking_target_id"] in toml_target_ids
                for target in active_targets
            )
            if not record or not active_targets:
                status = "Needs review"
            elif attached_count < len(active_targets):
                status = "Setup incomplete"
            else:
                status = "Ready to run"
            rows.append(
                {
                    "video_path": str(video_path),
                    "video_filename": video_path.name,
                    "video_id": record["video_id"] if record else None,
                    "video_type": record["video_type"] if record else self._provisional_video_type(str(video_path)),
                    "type_evidence": "approved setup" if record else "filename suggestion only",
                    "workflow_status": status,
                    "selected_cells": len(active_targets),
                    "attached_tomls": attached_count,
                }
            )
        return sorted(rows, key=lambda row: row["video_filename"].casefold())

    def list_session_browser(self, remote_path: str | None = None) -> dict[str, Any]:
        """Read one Finder-style directory column without exposing raw tables."""

        if remote_path is None:
            return {
                "path": None,
                "parent_path": None,
                "directories": [
                    {"name": root.name, "path": str(root), "kind": "root"}
                    for root in self.config.selectable_search_roots
                    if root.is_dir()
                ],
                "videos": [],
            }
        directory = self.config.canonical_search_directory(remote_path)
        directories: list[dict[str, str]] = []
        for child in directory.iterdir():
            if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
                continue
            try:
                allowed = self.config.canonical_search_directory(child)
            except ConfigurationError:
                continue
            directories.append({"name": allowed.name, "path": str(allowed), "kind": "directory"})
        parent = directory.parent
        parent_path = (
            str(parent)
            if any(parent.is_relative_to(root) for root in self.config.selectable_search_roots)
            else None
        )
        return {
            "path": str(directory),
            "parent_path": parent_path,
            "directories": sorted(directories, key=lambda row: row["name"].casefold()),
            "videos": self._browser_video_rows(directory),
        }

    def pipeline_queue(self) -> dict[str, Any]:
        """Inventory central drop roots into a human-facing work queue."""

        records: dict[str, dict[str, Any]] = {}
        target_rows: dict[str, list[dict[str, Any]]] = {}
        current_tomls: set[str] = set()
        current_runs: dict[str, dict[str, Any]] = {}
        if self.config.database_path.is_file():
            with self._lock(), connect_database(self.config.database_path) as connection:
                records = {row["video_path"]: dict(row) for row in connection.execute(
                    "SELECT * FROM videos WHERE registration_status = 'REGISTERED'"
                ).fetchall()}
                for row in connection.execute(
                    "SELECT * FROM tracking_targets WHERE target_status != 'VOIDED'"
                ).fetchall():
                    target_rows.setdefault(row["video_id"], []).append(dict(row))
                current_tomls = {row["tracking_target_id"] for row in connection.execute(
                    "SELECT tracking_target_id FROM toml_versions WHERE is_current = 1"
                ).fetchall()}
                run_table = connection.execute(
                    """
                    SELECT 1 FROM sqlite_master
                    WHERE type = 'table' AND name = 'idtracker_runs'
                    """
                ).fetchone()
                if run_table is not None:
                    current_runs = {
                        row["tracking_target_id"]: dict(row)
                        for row in connection.execute(
                            """
                            SELECT r.*
                            FROM idtracker_runs AS r
                            JOIN tracking_targets AS t
                              ON t.current_idtracker_run_id =
                                 r.idtracker_run_id
                            """
                        ).fetchall()
                    }
        items: list[dict[str, Any]] = []
        run_attention: list[dict[str, Any]] = []
        for root in self.config.video_roots:
            if not root.is_dir():
                continue
            for candidate in root.rglob("*"):
                if candidate.name.startswith(".") or candidate.is_symlink() or not candidate.is_file():
                    continue
                try:
                    video = self.config.canonical_video_path(candidate)
                except ConfigurationError:
                    continue
                record = records.get(str(video))
                targets = target_rows.get(record["video_id"], []) if record else []
                matched = sum(target["tracking_target_id"] in current_tomls for target in targets)
                if not targets:
                    state, next_action = "Needs cell review", "Select occupied cells"
                elif matched < len(targets):
                    state, next_action = "Setup incomplete", "Review TOMLs"
                else:
                    runs = [
                        current_runs.get(target["tracking_target_id"])
                        for target in targets
                    ]
                    actual_runs = [run for run in runs if run is not None]
                    run_states = {
                        run["run_state"] for run in actual_runs
                    }
                    if run_states & ATTENTION_RUN_STATES:
                        state = "IDtracker needs attention"
                        next_action = "Review failed cells"
                    elif run_states & {"PREPARING", "QUEUED", "RUNNING"}:
                        state = "IDtracker in progress"
                        next_action = "Monitor runs"
                    elif actual_runs and all(
                        run["run_state"] == "COMPLETE" for run in actual_runs
                    ) and len(actual_runs) == len(targets):
                        state = "IDtracker complete"
                        next_action = "Await Stage 13"
                    else:
                        state = "Ready for IDtracker"
                        next_action = "Submit ready cells"
                    for target in targets:
                        run = current_runs.get(target["tracking_target_id"])
                        if (
                            run is not None
                            and run["run_state"] in ATTENTION_RUN_STATES
                        ):
                            run_attention.append(
                                {
                                    "session": (
                                        _DATE_TOKEN.search(video.name).group(1)
                                        if _DATE_TOKEN.search(video.name)
                                        else "Unsorted date"
                                    ),
                                    "video_filename": video.name,
                                    "video_path": str(video),
                                    "tracking_target_id": target[
                                        "tracking_target_id"
                                    ],
                                    "cell_label": target["cell_label"],
                                    "idtracker_run_id": run[
                                        "idtracker_run_id"
                                    ],
                                    "run_state": run["run_state"],
                                    "error_message": run["error_message"],
                                    "next_action": "Review and retry explicitly",
                                }
                            )
                token = _DATE_TOKEN.search(video.name)
                session = token.group(1) if token else "Unsorted date"
                items.append({
                    "session": session, "session_evidence": "filename date token" if token else "no date token",
                    "video_path": str(video), "video_filename": video.name,
                    "video_type": record["video_type"] if record else self._provisional_video_type(str(video)),
                    "state": state, "next_action": next_action,
                    "selected_cells": len(targets), "approved_tomls": matched,
                })
        items.sort(key=lambda item: (item["session"], item["video_filename"].casefold()))
        run_attention.sort(
            key=lambda item: (
                item["session"],
                item["video_filename"].casefold(),
                item["cell_label"],
            )
        )
        return {"items": items, "run_attention": run_attention}

    def _matching_source_tomls(self, video_path: Path) -> list[Path]:
        """Read-only TOML discovery for one selected video, without auto-attachment."""

        video_stem = video_path.stem.casefold()
        matches: list[Path] = []
        for root in self.config.toml_roots:
            if not root.is_dir():
                continue
            for candidate in root.rglob("*.toml"):
                if (
                    candidate.name.startswith(".")
                    or candidate.is_symlink()
                    or not candidate.is_file()
                ):
                    continue
                try:
                    contents = candidate.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if (
                    video_stem in candidate.stem.casefold()
                    or str(video_path) in contents
                    or video_path.name in contents
                ):
                    matches.append(candidate.resolve(strict=True))
        return sorted(set(matches), key=lambda path: str(path).casefold())

    def review_video_setup(self, *, video_path: str) -> dict[str, Any]:
        """Return a no-write cell/TOML review draft for one selected MP4."""

        video = self.config.canonical_video_path(video_path)
        existing: dict[str, Any] | None = None
        active_targets: list[dict[str, Any]] = []
        current_tomls: dict[str, dict[str, Any]] = {}
        if self.config.database_path.is_file():
            with self._lock(), connect_database(self.config.database_path) as connection:
                row = connection.execute(
                    "SELECT * FROM videos WHERE video_path = ? AND registration_status = 'REGISTERED'",
                    (str(video),),
                ).fetchone()
                if row is not None:
                    existing = dict(row)
                    active_targets = [dict(item) for item in connection.execute(
                        "SELECT * FROM tracking_targets WHERE video_id = ? AND target_status != 'VOIDED' ORDER BY cell_label",
                        (existing["video_id"],),
                    ).fetchall()]
                    current_tomls = {
                        row["tracking_target_id"]: dict(row)
                        for row in connection.execute(
                            "SELECT * FROM toml_versions WHERE is_current = 1"
                        ).fetchall()
                    }
        video_type = existing["video_type"] if existing else self._provisional_video_type(str(video))
        known_cells = {
            target["cell_label"]: target for target in active_targets
        }
        attachments = []
        for source in self._matching_source_tomls(video):
            contents = source.read_text(encoding="utf-8", errors="replace")
            suffix = _CELL_SUFFIX.search(source.stem)
            cell_label = suffix.group("cell").upper() if suffix else None
            target = known_cells.get(cell_label or "")
            if target and target["tracking_target_id"] in current_tomls:
                status = "Already approved"
                evidence = "current immutable TOML version already exists for this cell"
            elif cell_label:
                status = "Suggested"
                if str(video) in contents:
                    evidence = "exact Firebird video path found inside TOML; filename supplies cell label"
                elif video.name in contents:
                    evidence = "exact video filename found inside TOML; filename supplies cell label"
                else:
                    evidence = "filename shares this video stem and contains this cell label"
            else:
                status = "Unmatched"
                evidence = "filename shares this video stem but no recognized cell label was found"
            attachments.append(
                {
                    "toml_path": str(source),
                    "toml_filename": source.name,
                    "suggested_cell_label": cell_label,
                    "status": status,
                    "evidence": evidence,
                    "current_target_id": target["tracking_target_id"] if target else None,
                }
            )
        cells = [
            {
                "cell_label": target["cell_label"],
                "selected": True,
                "toml_status": "Approved" if target["tracking_target_id"] in current_tomls else "Missing TOML",
            }
            for target in active_targets
        ]
        return {
            "video_path": str(video),
            "video_filename": video.name,
            "video_id": existing["video_id"] if existing else None,
            "video_type": video_type,
            "type_evidence": "approved setup" if existing else "filename suggestion only",
            "cells": cells,
            "tomls": attachments,
        }

    def generate_review_still(self, *, video_path: str) -> dict[str, Any]:
        """Generate or reuse a verified display still before setup approval."""

        video = self.config.canonical_video_path(video_path)
        video_id = generate_video_id(video)
        for candidate in sorted(self.config.stills_directory.glob(f"{video_id}__frame_*.png")):
            if candidate.is_file() and candidate.stat().st_size > 0:
                frame = int(candidate.stem.rsplit("_", 1)[-1])
                return {
                    "video_id": video_id,
                    "video_path": str(video),
                    "still_png_path": str(candidate),
                    "still_hash": sha256_file(candidate),
                    "still_frame_number": frame,
                    "still_generation_status": "SUCCESS",
                }
        still = generate_still_png(
            video, self.config.stills_directory, video_id,
            ffmpeg_executable=self.config.ffmpeg_executable, runner=self.still_runner,
        )
        still_hash = sha256_file(still.png_path)
        self._audit(
            action="generate_review_still",
            details={"video_path": str(video), "still_png_path": str(still.png_path), "still_hash": still_hash},
            authenticated_user=self.user_provider(),
        )
        return {
            "video_id": video_id,
            "video_path": str(video),
            "still_png_path": str(still.png_path),
            "still_hash": still_hash,
            "still_frame_number": still.frame_number,
            "still_generation_status": "SUCCESS",
        }

    def register_video(
        self,
        *,
        video_path: str,
        video_type: str,
    ) -> dict[str, Any]:
        canonical_path = self.config.canonical_video_path(video_path)
        authenticated_user = self.user_provider()
        with self._lock():
            initialize_database(self.config.database_path)
            initialize_discovery_schema(self.config.database_path)
            with connect_database(self.config.database_path) as connection:
                previous = connection.execute(
                    "SELECT * FROM videos WHERE video_path = ?",
                    (str(canonical_path),),
                ).fetchone()
            video = upsert_video(
                self.config.database_path,
                canonical_path,
                video_type=video_type,
                video_type_source="manual",
                created_by=authenticated_user,
            )
            mark_video_discovery_registered(
                self.config.database_path,
                canonical_path=canonical_path,
                video_id=video["video_id"],
            )
            result = dict(video)
            self._audit(
                action="register_video",
                details={
                    "video_id": video["video_id"],
                    "video_path": video["video_path"],
                    "video_type": video["video_type"],
                    "previous_video_type": (
                        previous["video_type"] if previous is not None else None
                    ),
                    "previous_video_type_source": (
                        previous["video_type_source"]
                        if previous is not None
                        else None
                    ),
                },
                authenticated_user=authenticated_user,
            )
        return result

    def approve_video_setup(
        self,
        *,
        video_path: str,
        video_type: str,
        cell_labels: list[str],
        toml_attachments: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Apply one reviewed setup decision while preserving raw sources/history."""

        video = self.config.canonical_video_path(video_path)
        normalized_type = video_type.strip().lower()
        if normalized_type not in {"ba", "fight"}:
            raise ValueError("approve setup requires video type ba or fight")
        normalized_cells = sorted({label.strip().upper() for label in cell_labels if label.strip()})
        if not normalized_cells:
            raise ValueError("select at least one occupied cell before approval")
        allowed_cells = {
            f"{row}{column}"
            for row in ("A", "B", "C", "D")
            for column in range(1, 6)
        } if normalized_type == "ba" else {
            f"{row}{column}"
            for row in ("A", "B", "C") for column in range(1, 5)
        }
        if any(label not in allowed_cells for label in normalized_cells):
            raise ValueError("selected cells do not match the chosen video layout")
        attachment_by_cell: dict[str, Path] = {}
        authenticated_user = self.user_provider()
        for attachment in toml_attachments:
            cell = attachment["cell_label"].strip().upper()
            if cell not in normalized_cells:
                raise ValueError("a TOML can be approved only for a selected cell")
            if cell in attachment_by_cell:
                raise ValueError("only one TOML may be approved for each cell at a time")
            attachment_by_cell[cell] = self._canonical_toml_source(
                attachment["toml_path"], authenticated_user=authenticated_user
            )

        with self._lock():
            initialize_database(self.config.database_path)
            initialize_discovery_schema(self.config.database_path)
            initialize_toml_schema(self.config.database_path)
            preview = self.generate_review_still(video_path=str(video))
            registered = upsert_video(
                self.config.database_path,
                video,
                video_type=normalized_type,
                video_type_source="reviewed_setup",
                created_by=authenticated_user,
            )
            record_still_success(
                self.config.database_path,
                registered["video_id"],
                frame_number=preview["still_frame_number"],
                still_png_path=preview["still_png_path"],
                still_hash=preview["still_hash"],
            )
            mark_video_discovery_registered(
                self.config.database_path,
                canonical_path=video,
                video_id=registered["video_id"],
            )
            with connect_database(self.config.database_path) as connection:
                all_targets = [dict(row) for row in connection.execute(
                    "SELECT * FROM tracking_targets WHERE video_id = ?",
                    (registered["video_id"],),
                ).fetchall()]
            restore_ids = [
                row["tracking_target_id"] for row in all_targets
                if row["cell_label"] in normalized_cells and row["target_status"] == "VOIDED"
            ]
            if restore_ids:
                restore_tracking_targets(
                    self.config.database_path, restore_ids,
                    reason="restored by reviewed setup approval", created_by=authenticated_user,
                )
            void_ids = [
                row["tracking_target_id"] for row in all_targets
                if row["cell_label"] not in normalized_cells and row["target_status"] != "VOIDED"
            ]
            if void_ids:
                blocked = [
                    row["cell_label"] for row in all_targets
                    if row["tracking_target_id"] in void_ids
                    and any(row.get(field) for field in ("current_idtracker_run_id", "current_postprocessing_run_id", "current_qc_decision_id"))
                ]
                if blocked:
                    raise ValueError("cannot remove cells with downstream workflow history: " + ", ".join(sorted(blocked)))
                void_tracking_targets(
                    self.config.database_path, void_ids,
                    reason="removed by reviewed setup approval", created_by=authenticated_user,
                )
            created = create_tracking_targets_idempotent(
                self.config.database_path,
                registered["video_id"], normalized_cells, normalized_type,
                created_by=authenticated_user,
            )
            with connect_database(self.config.database_path) as connection:
                target_by_cell = {
                    row["cell_label"]: row["tracking_target_id"]
                    for row in connection.execute(
                        "SELECT cell_label, tracking_target_id FROM tracking_targets WHERE video_id = ? AND target_status != 'VOIDED'",
                        (registered["video_id"],),
                    ).fetchall()
                }
            imported: list[dict[str, Any]] = []
            for cell, source in attachment_by_cell.items():
                result = import_toml_version(
                    self.config.database_path,
                    source_path=source,
                    registry_directory=self.config.toml_registry_directory,
                    tracking_target_id=target_by_cell[cell],
                    created_by=authenticated_user,
                    import_method="remote_firebird_selection",
                    match_confidence="USER_APPROVED",
                    match_evidence="operator approved suggestion in Finder-style setup review",
                )
                mark_toml_discovery_attached(
                    self.config.database_path,
                    canonical_path=source,
                    toml_version_id=result["toml_version"]["toml_version_id"],
                )
                imported.append(result)
            export_path = export_tracking_targets_csv(
                self.config.database_path,
                self.config.exports_directory / "tracking_targets_latest.csv",
            )
            self._audit(
                action="approve_video_setup",
                details={
                    "video_id": registered["video_id"], "video_path": str(video),
                    "video_type": normalized_type, "selected_cells": normalized_cells,
                    "approved_toml_cells": sorted(attachment_by_cell),
                    "voided_target_ids": void_ids, "restored_target_ids": restore_ids,
                    "created_target_ids": [row["tracking_target_id"] for row in created["created"]],
                    "target_export_path": str(export_path), "target_export_hash": sha256_file(export_path),
                },
                authenticated_user=authenticated_user,
            )
        with connect_database(self.config.database_path) as connection:
            active_ids = [
                row[0] for row in connection.execute(
                    "SELECT tracking_target_id FROM tracking_targets WHERE video_id = ? AND target_status != 'VOIDED'",
                    (registered["video_id"],),
                ).fetchall()
            ]
            if active_ids:
                current_count = connection.execute(
                    "SELECT COUNT(*) FROM toml_versions WHERE is_current = 1 "
                    "AND tracking_target_id IN ("
                    + ",".join("?" for _ in active_ids)
                    + ")",
                    active_ids,
                ).fetchone()[0]
            else:
                current_count = 0
        return {
            "video_id": registered["video_id"],
            "workflow_status": "Ready to run" if active_ids and current_count == len(active_ids) else "Setup incomplete",
            "created_targets": len(created["created"]),
            "restored_targets": len(restore_ids),
            "voided_targets": len(void_ids),
            "imported_tomls": len(imported),
        }

    def list_videos(self) -> dict[str, Any]:
        if not self.config.database_path.is_file():
            return {"videos": []}
        with self._lock(), connect_database(
            self.config.database_path
        ) as connection:
            rows = connection.execute(
                "SELECT * FROM videos WHERE registration_status = 'REGISTERED' "
                "ORDER BY video_path"
            ).fetchall()
        return {"videos": [dict(row) for row in rows]}

    @staticmethod
    def _provisional_video_type(path: str) -> str:
        """Return transparent filename evidence, never authoritative metadata."""

        name = Path(path).name.lower()
        if "fight" in name:
            return "fight"
        if "_ba" in name or "ba_" in name:
            return "ba"
        return "unknown"

    @staticmethod
    def _session_date_token(value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        token = value.strip().replace("-", "")
        if len(token) != 8 or not token.isdigit():
            raise ValueError("date must be YYYY-MM-DD or YYYYMMDD")
        return token

    def find_session_workspace(
        self,
        *,
        date: str | None,
        act: str | None,
        video_type: str | None,
        text: str | None,
        search_root: str | None,
    ) -> dict[str, Any]:
        """Return a read-only, evidence-labelled view of a daily session.

        Filename tokens help an operator find candidates; they do not register a
        video, attach a TOML, or establish scientific identity.
        """

        if not self.config.database_path.is_file():
            return {
                "candidates": [], "targets": [], "toml_versions": [],
                "unattached_tomls": [], "proposed_toml_matches": [],
            }
        date_token = self._session_date_token(date)
        normalized_act = act.strip().upper() if act and act.strip() else None
        normalized_type = video_type.strip().lower() if video_type and video_type.strip() else None
        if normalized_type not in {None, "ba", "fight", "other", "unknown"}:
            raise ValueError("video_type must be ba, fight, other, unknown, or empty")
        normalized_text = text.strip().lower() if text and text.strip() else None
        selected_root = (
            self.config.canonical_search_directory(search_root)
            if search_root and search_root.strip()
            else None
        )

        def matches(path: str, candidate_type: str) -> bool:
            if selected_root and not Path(path).is_relative_to(selected_root):
                return False
            name = Path(path).name
            haystack = f"{name} {path}".lower()
            if date_token and date_token not in haystack.replace("-", ""):
                return False
            if normalized_act and normalized_act.lower() not in haystack:
                return False
            if normalized_text and normalized_text not in haystack:
                return False
            if normalized_type and candidate_type != normalized_type:
                return False
            return True

        with self._lock(), connect_database(self.config.database_path) as connection:
            videos = [dict(row) for row in connection.execute(
                "SELECT * FROM videos ORDER BY video_path"
            ).fetchall()]
            discovery_exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'file_discoveries'"
            ).fetchone() is not None
            discoveries = []
            if discovery_exists:
                discoveries = [dict(row) for row in connection.execute(
                    "SELECT * FROM file_discoveries WHERE file_kind = 'video' "
                    "AND registered_video_id IS NULL "
                    "AND availability_status = 'PRESENT' "
                    "AND discovery_status IN ('DISCOVERED', 'CHANGED') "
                    "ORDER BY canonical_path"
                ).fetchall()]
            targets = [dict(row) for row in connection.execute(
                "SELECT * FROM tracking_targets WHERE target_status != 'VOIDED' "
                "ORDER BY video_path, cell_label, analysis_type"
            ).fetchall()]
            toml_exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'toml_versions'"
            ).fetchone() is not None
            toml_versions = []
            if toml_exists:
                toml_versions = [dict(row) for row in connection.execute(
                    "SELECT * FROM toml_versions ORDER BY tracking_target_id, toml_version_number"
                ).fetchall()]
            unattached_tomls = []
            if discovery_exists:
                unattached_tomls = [dict(row) for row in connection.execute(
                    "SELECT * FROM file_discoveries WHERE file_kind = 'toml' "
                    "AND attached_toml_version_id IS NULL "
                    "AND availability_status = 'PRESENT' "
                    "AND discovery_status IN ('DISCOVERED', 'CHANGED') "
                    "ORDER BY canonical_path"
                ).fetchall()]

        candidates: list[dict[str, Any]] = []
        selected_video_ids: set[str] = set()
        for video in videos:
            if not matches(video["video_path"], video["video_type"]):
                continue
            selected_video_ids.add(video["video_id"])
            candidates.append({
                "candidate_status": "REGISTERED",
                "video_id": video["video_id"],
                "video_path": video["video_path"],
                "video_filename": video["video_filename"],
                "video_type": video["video_type"],
                "type_evidence": "registered video type",
                "match_evidence": "registered record; filename/path filters only",
            })
        for discovery in discoveries:
            provisional_type = self._provisional_video_type(discovery["canonical_path"])
            if not matches(discovery["canonical_path"], provisional_type):
                continue
            candidates.append({
                "candidate_status": discovery["discovery_status"],
                "video_id": None,
                "video_path": discovery["canonical_path"],
                "video_filename": Path(discovery["canonical_path"]).name,
                "video_type": provisional_type,
                "type_evidence": "provisional filename token",
                "match_evidence": "unregistered discovery; review before registration",
            })

        workspace_targets = [
            target for target in targets if target["video_id"] in selected_video_ids
        ]
        selected_target_ids = {
            target["tracking_target_id"] for target in workspace_targets
        }
        workspace_tomls = [
            version for version in toml_versions
            if version["tracking_target_id"] in selected_target_ids
        ]
        possible_unattached = [
            {
                "toml_path": row["canonical_path"],
                "discovery_status": row["discovery_status"],
                "match_evidence": "filename/path filter only; not attached",
            }
            for row in unattached_tomls
            if matches(row["canonical_path"], self._provisional_video_type(row["canonical_path"]))
        ]
        proposed_toml_matches: list[dict[str, Any]] = []
        for toml in possible_unattached:
            try:
                suggestions = suggest_target_matches(
                    self.config.database_path, toml["toml_path"]
                )
            except (OSError, ValueError):
                continue
            for suggestion in suggestions:
                if suggestion["tracking_target_id"] not in selected_target_ids:
                    continue
                toml_stem = Path(toml["toml_path"]).stem.lower()
                video_stem = Path(suggestion["video_filename"]).stem.lower()
                filename_has_same_video = video_stem in toml_stem
                evidence_is_video_identity = suggestion["match_confidence"] in {
                    "EXACT_SIDECAR",
                    "EXACT_VIDEO_PATH",
                    "EXACT_VIDEO_FILENAME",
                }
                if not filename_has_same_video and not evidence_is_video_identity:
                    continue
                proposed_toml_matches.append(
                    {
                        "toml_path": toml["toml_path"],
                        "tracking_target_id": suggestion["tracking_target_id"],
                        "cell_label": suggestion["cell_label"],
                        "confidence": suggestion["match_confidence"],
                        "evidence": suggestion["match_evidence"],
                    }
                )
        return {
            "candidates": candidates,
            "targets": workspace_targets,
            "toml_versions": workspace_tomls,
            "unattached_tomls": possible_unattached,
            "proposed_toml_matches": proposed_toml_matches,
        }

    def scan_files(self) -> dict[str, Any]:
        """Inventory new/changed videos and TOMLs in approved roots."""

        authenticated_user = self.user_provider()
        with self._lock():
            initialize_database(self.config.database_path)
            try:
                result = scan_discovery_roots(
                    self.config.database_path,
                    self.config,
                    authenticated_user=authenticated_user,
                )
            except (OSError, sqlite3.Error, ValueError) as error:
                self._audit(
                    action="scan_files",
                    details={
                        "status": "FAILED",
                        "error": str(error),
                    },
                    authenticated_user=authenticated_user,
                )
                raise
            self._audit(
                action="scan_files",
                details={
                    "status": "COMPLETE",
                    **{
                        key: result[key]
                        for key in (
                            "scan_id",
                            "files_seen",
                            "discovered_count",
                            "changed_count",
                            "missing_count",
                            "unstable_count",
                            "issue_count",
                            "ignored_count",
                        )
                    },
                },
                authenticated_user=authenticated_user,
            )
        return result

    def list_file_discoveries(
        self,
        *,
        file_kind: str | None = None,
    ) -> dict[str, Any]:
        if not self.config.database_path.is_file():
            return {"discoveries": []}
        with self._lock():
            initialize_discovery_schema(self.config.database_path)
            rows = list_discoveries(
                self.config.database_path,
                file_kind=file_kind,
            )
        return {"discoveries": rows}

    def get_still_status(self, *, video_id: str) -> dict[str, Any]:
        if not self.config.database_path.is_file():
            raise ValueError(f"unknown video_id: {video_id}")
        with self._lock(), connect_database(
            self.config.database_path
        ) as connection:
            row = connection.execute(
                """
                SELECT video_id, video_path, still_frame_number, still_png_path,
                       still_created_at, still_hash, still_generation_status,
                       still_generation_error
                FROM videos
                WHERE video_id = ?
                """,
                (video_id,),
            ).fetchone()
        if row is None:
            raise ValueError(f"unknown video_id: {video_id}")
        return dict(row)

    def generate_still(self, *, video_id: str) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            if not self.config.database_path.is_file():
                raise ValueError(f"unknown video_id: {video_id}")
            with connect_database(self.config.database_path) as connection:
                video = connection.execute(
                    "SELECT * FROM videos WHERE video_id = ?",
                    (video_id,),
                ).fetchone()
            if video is None:
                raise ValueError(f"unknown video_id: {video_id}")
            canonical_video_path = self.config.canonical_video_path(
                video["video_path"]
            )

            try:
                still = generate_still_png(
                    canonical_video_path,
                    self.config.stills_directory,
                    video_id,
                    ffmpeg_executable=self.config.ffmpeg_executable,
                    runner=self.still_runner,
                )
            except (StillGenerationError, OSError) as error:
                record_still_failure(
                    self.config.database_path,
                    video_id,
                    error_message=str(error) or type(error).__name__,
                )
                self._audit(
                    action="generate_still",
                    details={
                        "video_id": video_id,
                        "status": "FAILED",
                        "error": str(error),
                    },
                    authenticated_user=authenticated_user,
                )
                raise

            still_hash = sha256_file(still.png_path)
            updated = record_still_success(
                self.config.database_path,
                video_id,
                frame_number=still.frame_number,
                still_png_path=still.png_path,
                still_hash=still_hash,
            )
            self._audit(
                action="generate_still",
                details={
                    "video_id": video_id,
                    "status": "SUCCESS",
                    "still_frame_number": still.frame_number,
                    "still_png_path": str(still.png_path),
                    "still_hash": still_hash,
                },
                authenticated_user=authenticated_user,
            )
        return dict(updated)

    def export_videos(self) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            initialize_database(self.config.database_path)
            output_path = export_videos_csv(
                self.config.database_path,
                self.config.exports_directory / "videos.csv",
            )
            output_hash = sha256_file(output_path)
            self._audit(
                action="export_videos",
                details={
                    "output_path": str(output_path),
                    "output_hash": output_hash,
                },
                authenticated_user=authenticated_user,
            )
        return {
            "output_path": str(output_path),
            "output_hash": output_hash,
        }

    def list_targets(
        self, *, video_id: str | None = None, include_voided: bool = False
    ) -> dict[str, Any]:
        if not self.config.database_path.is_file():
            return {"targets": []}
        with self._lock():
            initialize_database(self.config.database_path)
            targets = list_tracking_targets(
                self.config.database_path,
                video_id=video_id,
                include_voided=include_voided,
            )
        return {"targets": targets}

    def unregister_registered_video(
        self, *, video_id: str, reason: str
    ) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            initialize_database(self.config.database_path)
            result = unregister_video(
                self.config.database_path,
                video_id,
                reason=reason,
                created_by=authenticated_user,
            )
            mark_video_discovery_unregistered(
                self.config.database_path,
                canonical_path=result["video"]["video_path"],
            )
            self._audit(
                action="unregister_video",
                details={
                    "video_id": video_id,
                    "video_path": result["video"]["video_path"],
                    "reason": reason,
                    "status": result["status"],
                },
                authenticated_user=authenticated_user,
            )
        return result

    def void_targets(
        self, *, tracking_target_ids: list[str], reason: str
    ) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            initialize_database(self.config.database_path)
            result = void_tracking_targets(
                self.config.database_path,
                tracking_target_ids,
                reason=reason,
                created_by=authenticated_user,
            )
            output_path = export_tracking_targets_csv(
                self.config.database_path,
                self.config.exports_directory / "tracking_targets_latest.csv",
            )
            output_hash = sha256_file(output_path)
            self._audit(
                action="void_tracking_targets",
                details={
                    "tracking_target_ids": tracking_target_ids,
                    "reason": reason,
                    "voided_target_ids": [
                        row["tracking_target_id"] for row in result["voided"]
                    ],
                    "already_voided_target_ids": [
                        row["tracking_target_id"]
                        for row in result["already_voided"]
                    ],
                    "export_path": str(output_path),
                    "export_hash": output_hash,
                },
                authenticated_user=authenticated_user,
            )
        return {**result, "export_path": str(output_path), "export_hash": output_hash}

    def restore_targets(
        self, *, tracking_target_ids: list[str], reason: str
    ) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            initialize_database(self.config.database_path)
            result = restore_tracking_targets(
                self.config.database_path,
                tracking_target_ids,
                reason=reason,
                created_by=authenticated_user,
            )
            output_path = export_tracking_targets_csv(
                self.config.database_path,
                self.config.exports_directory / "tracking_targets_latest.csv",
            )
            output_hash = sha256_file(output_path)
            self._audit(
                action="restore_tracking_targets",
                details={
                    "tracking_target_ids": tracking_target_ids,
                    "reason": reason,
                    "restored_target_ids": [
                        row["tracking_target_id"] for row in result["restored"]
                    ],
                    "export_path": str(output_path),
                    "export_hash": output_hash,
                },
                authenticated_user=authenticated_user,
            )
        return {**result, "export_path": str(output_path), "export_hash": output_hash}

    def create_targets(
        self,
        *,
        video_id: str,
        cell_labels: list[str],
        analysis_type: str,
    ) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            initialize_database(self.config.database_path)
            with connect_database(self.config.database_path) as connection:
                video = connection.execute(
                    """
                    SELECT still_png_path, still_hash,
                           still_generation_status
                    FROM videos
                    WHERE video_id = ?
                    """,
                    (video_id,),
                ).fetchone()
            if video is None:
                raise ValueError(f"unknown video_id: {video_id}")
            if (
                video["still_generation_status"] != "SUCCESS"
                or not video["still_png_path"]
                or not video["still_hash"]
            ):
                raise ValueError(
                    "target creation requires a successfully generated still"
                )
            still_path = Path(video["still_png_path"]).resolve(strict=False)
            if not still_path.is_relative_to(
                self.config.stills_directory.resolve(strict=False)
            ):
                raise ValueError(
                    "registered still is outside the authoritative still root"
                )
            if not still_path.is_file():
                raise ValueError("registered still file is missing")
            actual_still_hash = sha256_file(still_path)
            if actual_still_hash != video["still_hash"]:
                raise ValueError(
                    "registered still hash mismatch; regenerate the still"
                )
            result = create_tracking_targets_idempotent(
                self.config.database_path,
                video_id,
                cell_labels,
                analysis_type,
                created_by=authenticated_user,
            )
            output_path = export_tracking_targets_csv(
                self.config.database_path,
                self.config.exports_directory
                / "tracking_targets_latest.csv",
            )
            output_hash = sha256_file(output_path)
            self._audit(
                action="create_tracking_targets",
                details={
                    "video_id": video_id,
                    "analysis_type": analysis_type,
                    "requested_cell_labels": cell_labels,
                    "verified_still_hash": actual_still_hash,
                    "created_target_ids": [
                        row["tracking_target_id"]
                        for row in result["created"]
                    ],
                    "existing_target_ids": [
                        row["tracking_target_id"]
                        for row in result["existing"]
                    ],
                    "export_path": str(output_path),
                    "export_hash": output_hash,
                },
                authenticated_user=authenticated_user,
            )
        return {
            **result,
            "export_path": str(output_path),
            "export_hash": output_hash,
        }

    def export_targets(self) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            initialize_database(self.config.database_path)
            output_path = export_tracking_targets_csv(
                self.config.database_path,
                self.config.exports_directory
                / "tracking_targets_latest.csv",
            )
            output_hash = sha256_file(output_path)
            self._audit(
                action="export_tracking_targets",
                details={
                    "output_path": str(output_path),
                    "output_hash": output_hash,
                },
                authenticated_user=authenticated_user,
            )
        return {
            "output_path": str(output_path),
            "output_hash": output_hash,
        }

    def _user_upload_directory(self, authenticated_user: str) -> Path:
        safe_user = _SAFE_FILENAME.sub("_", authenticated_user).strip("._")
        if not safe_user:
            raise ValueError("authenticated username is unsafe for upload path")
        return self.config.toml_upload_directory / safe_user

    def _canonical_toml_source(
        self, path: str, *, authenticated_user: str
    ) -> Path:
        candidate = Path(path)
        if not candidate.is_absolute():
            raise ConfigurationError("TOML path must be absolute")
        if candidate.is_symlink():
            raise ConfigurationError("TOML source must not be a symlink")
        candidate = candidate.resolve(strict=True)
        allowed_roots = (
            *self.config.toml_roots,
            self._user_upload_directory(authenticated_user),
        )
        if not any(candidate.is_relative_to(root) for root in allowed_roots):
            raise ConfigurationError(
                "TOML path is outside configured roots and the user's upload "
                "directory"
            )
        if candidate.suffix.lower() != ".toml" or not candidate.is_file():
            raise ConfigurationError("TOML source must be a regular .toml file")
        return candidate

    def prepare_toml_upload(self, *, filename: str) -> dict[str, Any]:
        basename = Path(filename).name
        if basename != filename or not basename.lower().endswith(".toml"):
            raise ValueError("filename must be one .toml basename")
        sanitized = _SAFE_FILENAME.sub("_", basename).strip("._")
        if not sanitized or not sanitized.lower().endswith(".toml"):
            raise ValueError("filename is unsafe after normalization")
        authenticated_user = self.user_provider()
        with self._lock():
            upload_directory = self._user_upload_directory(authenticated_user)
            upload_directory.mkdir(parents=True, exist_ok=True)
            remote_path = upload_directory / (
                f"upload_{uuid.uuid4().hex}__{sanitized}"
            )
            self._audit(
                action="prepare_toml_upload",
                details={
                    "original_filename": basename,
                    "remote_upload_path": str(remote_path),
                },
                authenticated_user=authenticated_user,
            )
        return {"remote_upload_path": str(remote_path)}

    def inspect_toml(self, *, toml_path: str) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            initialize_database(self.config.database_path)
            initialize_toml_schema(self.config.database_path)
            source = self._canonical_toml_source(
                toml_path, authenticated_user=authenticated_user
            )
            source_hash = sha256_path(source)
            suggestions = suggest_target_matches(
                self.config.database_path, source
            )
        return {
            "toml_path": str(source),
            "toml_hash": source_hash,
            "suggestions": suggestions,
        }

    def attach_toml(
        self, *, toml_path: str, tracking_target_id: str
    ) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            initialize_database(self.config.database_path)
            initialize_toml_schema(self.config.database_path)
            source = self._canonical_toml_source(
                toml_path, authenticated_user=authenticated_user
            )
            suggestions = suggest_target_matches(
                self.config.database_path, source
            )
            selected_suggestion = next(
                (
                    suggestion
                    for suggestion in suggestions
                    if suggestion["tracking_target_id"]
                    == tracking_target_id
                ),
                None,
            )
            if selected_suggestion is None:
                match_confidence = "MANUAL"
                match_evidence = (
                    "user manually selected target; no ranked evidence matched"
                )
            else:
                match_confidence = selected_suggestion["match_confidence"]
                match_evidence = selected_suggestion["match_evidence"]
            upload_root = self._user_upload_directory(authenticated_user)
            import_method = (
                "mac_ssh_upload"
                if source.is_relative_to(upload_root)
                else "remote_firebird_selection"
            )
            result = import_toml_version(
                self.config.database_path,
                source_path=source,
                registry_directory=self.config.toml_registry_directory,
                tracking_target_id=tracking_target_id,
                created_by=authenticated_user,
                import_method=import_method,
                match_confidence=match_confidence,
                match_evidence=match_evidence,
            )
            version = result["toml_version"]
            mark_toml_discovery_attached(
                self.config.database_path,
                canonical_path=source,
                toml_version_id=version["toml_version_id"],
            )
            self._audit(
                action="attach_toml",
                details={
                    "status": result["status"],
                    "tracking_target_id": tracking_target_id,
                    "toml_version_id": version["toml_version_id"],
                    "toml_hash": version["toml_hash"],
                    "original_toml_path": str(source),
                    "toml_registry_path": version["toml_registry_path"],
                    "sidecar_metadata_path": version[
                        "sidecar_metadata_path"
                    ],
                    "match_confidence": match_confidence,
                    "match_evidence": match_evidence,
                },
                authenticated_user=authenticated_user,
            )
        return result

    def list_tomls(
        self, *, tracking_target_id: str | None = None
    ) -> dict[str, Any]:
        if not self.config.database_path.is_file():
            return {"toml_versions": []}
        with self._lock():
            initialize_toml_schema(self.config.database_path)
            rows = list_toml_versions(
                self.config.database_path,
                tracking_target_id=tracking_target_id,
            )
        return {"toml_versions": rows}

    def launch_idtracker_run(
        self,
        *,
        tracking_target_id: str,
        retry_of_idtracker_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Prepare and submit one audited attempt through Prefect."""

        authenticated_user = self.user_provider()
        with self._lock():
            run = prepare_idtracker_run(
                self.config.database_path,
                tracking_target_id=tracking_target_id,
                runs_directory=self.config.idtracker_runs_directory,
                created_by=authenticated_user,
                retry_of_idtracker_run_id=retry_of_idtracker_run_id,
            )
            self._audit(
                action="prepare_idtracker_run",
                details={
                    "idtracker_run_id": run["idtracker_run_id"],
                    "tracking_target_id": tracking_target_id,
                    "toml_version_id": run["toml_version_id"],
                    "attempt_number": run["attempt_number"],
                    "retry_of_idtracker_run_id": retry_of_idtracker_run_id,
                    "submission_manifest_path": run[
                        "submission_manifest_path"
                    ],
                },
                authenticated_user=authenticated_user,
            )

        submission_started = False

        def submit() -> dict[str, Any]:
            nonlocal submission_started
            submission_started = True
            return call_scheduler_adapter(
                self.config.idtracker_scheduler_adapter,
                "submit",
                run,
                runner=self.idtracker_runner,
            )

        receipt: dict[str, Any] | None = None
        try:
            receipt = self.orchestration_submitter(
                run["idtracker_run_id"], submit
            )
            if (
                receipt.get("flow_state") != "Completed"
                or not isinstance(receipt.get("submission"), dict)
            ):
                raise ValueError(
                    receipt.get("error_message")
                    or "Prefect did not complete IDtracker submission"
                )
            submission = receipt["submission"]
            flow_run_id = receipt.get("prefect_flow_run_id")
            if not isinstance(flow_run_id, str) or not flow_run_id.strip():
                raise ValueError(
                    "Prefect submission omitted prefect_flow_run_id"
                )
            scheduler_job_id = submission.get("scheduler_job_id")
            if (
                not isinstance(scheduler_job_id, str)
                or not scheduler_job_id.strip()
            ):
                raise ValueError(
                    "Prefect submission omitted scheduler_job_id"
                )
            scheduler_job_id = scheduler_job_id.strip()
        except Exception as error:
            flow_run_id = (
                receipt.get("prefect_flow_run_id")
                if isinstance(receipt, dict)
                else None
            )
            with self._lock():
                failed = transition_idtracker_run(
                    self.config.database_path,
                    run["idtracker_run_id"],
                    new_state=(
                        "STALLED" if submission_started else "FAILED"
                    ),
                    reason=(
                        "scheduler submission outcome is uncertain"
                        if submission_started
                        else "Prefect failed before scheduler submission"
                    ),
                    updated_by=authenticated_user,
                    prefect_flow_run_id=flow_run_id,
                    error_message=str(error) or type(error).__name__,
                )
                self._audit(
                    action="launch_idtracker_run",
                    details={
                        "idtracker_run_id": run["idtracker_run_id"],
                        "tracking_target_id": tracking_target_id,
                        "status": failed["run_state"],
                        "prefect_flow_run_id": flow_run_id,
                        "error": failed["error_message"],
                    },
                    authenticated_user=authenticated_user,
                )
            raise ValueError(
                "IDtracker submission did not complete cleanly and was "
                "preserved as attempt "
                f"{run['idtracker_run_id']}: {error}"
            ) from error

        with self._lock():
            queued = transition_idtracker_run(
                self.config.database_path,
                run["idtracker_run_id"],
                new_state="QUEUED",
                reason="Prefect completed scheduler submission",
                updated_by=authenticated_user,
                prefect_flow_run_id=flow_run_id,
                scheduler_job_id=scheduler_job_id,
            )
            self._audit(
                action="launch_idtracker_run",
                details={
                    "idtracker_run_id": queued["idtracker_run_id"],
                    "tracking_target_id": tracking_target_id,
                    "status": queued["run_state"],
                    "prefect_flow_run_id": queued["prefect_flow_run_id"],
                    "scheduler_job_id": queued["scheduler_job_id"],
                    "attempt_number": queued["attempt_number"],
                },
                authenticated_user=authenticated_user,
            )
        return queued

    def list_runs(
        self, *, tracking_target_id: str | None = None
    ) -> dict[str, Any]:
        if not self.config.database_path.is_file():
            return {"idtracker_runs": []}
        with self._lock():
            rows = list_idtracker_runs(
                self.config.database_path,
                tracking_target_id=tracking_target_id,
            )
        return {"idtracker_runs": rows}

    def export_runs(self) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            output_path = export_idtracker_runs_csv(
                self.config.database_path,
                self.config.exports_directory / "idtracker_runs.csv",
            )
            output_hash = sha256_file(output_path)
            self._audit(
                action="export_idtracker_runs",
                details={
                    "output_path": str(output_path),
                    "output_hash": output_hash,
                },
                authenticated_user=authenticated_user,
            )
        return {
            "output_path": str(output_path),
            "output_hash": output_hash,
        }

    def refresh_idtracker_run(
        self, *, idtracker_run_id: str
    ) -> dict[str, Any]:
        """Poll the fixed scheduler adapter and reconcile its state."""

        authenticated_user = self.user_provider()
        with self._lock():
            run = get_idtracker_run(
                self.config.database_path, idtracker_run_id
            )
        if run["run_state"] not in {"QUEUED", "RUNNING", "STALLED"}:
            raise ValueError(
                "only queued, running, or stalled IDtracker runs can be "
                "cancelled"
            )
        status = call_scheduler_adapter(
            self.config.idtracker_scheduler_adapter,
            "status",
            run,
            runner=self.idtracker_runner,
        )
        with self._lock():
            updated = transition_idtracker_run(
                self.config.database_path,
                idtracker_run_id,
                new_state=status["run_state"],
                reason="scheduler status refresh",
                updated_by=authenticated_user,
                error_message=status.get("error_message"),
            )
            self._audit(
                action="refresh_idtracker_run",
                details={
                    "idtracker_run_id": idtracker_run_id,
                    "run_state": updated["run_state"],
                    "scheduler_job_id": updated["scheduler_job_id"],
                    "error_message": updated["error_message"],
                },
                authenticated_user=authenticated_user,
            )
        return updated

    def cancel_idtracker_run(
        self, *, idtracker_run_id: str
    ) -> dict[str, Any]:
        """Cancel only a known attempt through the fixed scheduler adapter."""

        authenticated_user = self.user_provider()
        with self._lock():
            run = get_idtracker_run(
                self.config.database_path, idtracker_run_id
            )
        status = call_scheduler_adapter(
            self.config.idtracker_scheduler_adapter,
            "cancel",
            run,
            runner=self.idtracker_runner,
        )
        if status["run_state"] != "CANCELLED":
            raise ValueError(
                "scheduler adapter did not confirm cancellation"
            )
        with self._lock():
            updated = transition_idtracker_run(
                self.config.database_path,
                idtracker_run_id,
                new_state="CANCELLED",
                reason="operator requested scheduler cancellation",
                updated_by=authenticated_user,
                error_message=status.get("error_message"),
            )
            self._audit(
                action="cancel_idtracker_run",
                details={
                    "idtracker_run_id": idtracker_run_id,
                    "run_state": updated["run_state"],
                    "scheduler_job_id": updated["scheduler_job_id"],
                },
                authenticated_user=authenticated_user,
            )
        return updated

    def scan_legacy_data(self) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            result = scan_existing_data(
                self.config.database_path,
                self.config,
                authenticated_user=authenticated_user,
            )
            target_export_path = export_tracking_targets_csv(
                self.config.database_path,
                self.config.exports_directory
                / "tracking_targets_latest.csv",
            )
            result["tracking_targets_export"] = {
                "path": str(target_export_path),
                "sha256": sha256_file(target_export_path),
            }
            self._audit(
                action="scan_existing_data",
                details={
                    "legacy_scan_id": result["legacy_scan_id"],
                    "roots": result["roots"],
                    "files_seen": result["files_seen"],
                    "issue_count": result["issue_count"],
                    "toml_reviews": result["toml_reviews"],
                    "orphan_sessions": result["orphan_sessions"],
                    "duplicate_candidates": result[
                        "duplicate_candidates"
                    ],
                },
                authenticated_user=authenticated_user,
            )
        return result

    def list_legacy_reviews(self) -> dict[str, Any]:
        if not self.config.database_path.is_file():
            return {
                "orphan_sessions": [],
                "toml_identity_reviews": [],
                "duplicate_candidates": [],
            }
        with self._lock():
            return {
                "orphan_sessions": list_orphan_sessions(
                    self.config.database_path
                ),
                "toml_identity_reviews": list_toml_identity_reviews(
                    self.config.database_path
                ),
                "duplicate_candidates": list_duplicate_candidates(
                    self.config.database_path
                ),
            }

    def export_legacy_reports(self) -> dict[str, Any]:
        authenticated_user = self.user_provider()
        with self._lock():
            reports = export_legacy_review_reports(
                self.config.database_path,
                self.config.exports_directory,
            )
            self._audit(
                action="export_legacy_review_reports",
                details={"reports": reports},
                authenticated_user=authenticated_user,
            )
        return {"reports": reports}

    def dispatch(self, action: str, parameters: dict[str, Any]) -> dict[str, Any]:
        if action == "health":
            self._require_parameters(action, parameters, allowed=frozenset())
            return self.health()
        if action == "orchestration_status":
            self._require_parameters(action, parameters, allowed=frozenset())
            return self.orchestration_status()
        if action == "list_directory":
            self._require_parameters(
                action, parameters, allowed=frozenset({"remote_path"})
            )
            remote_path = parameters.get("remote_path")
            if remote_path is not None and not isinstance(remote_path, str):
                raise ProtocolError("remote_path must be a string or null")
            return self.list_directory(remote_path)
        if action == "register_video":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"video_path", "video_type"}),
                required=frozenset({"video_path", "video_type"}),
            )
            if not isinstance(parameters["video_path"], str):
                raise ProtocolError("video_path must be a string")
            if not isinstance(parameters["video_type"], str):
                raise ProtocolError("video_type must be a string")
            return self.register_video(
                video_path=parameters["video_path"],
                video_type=parameters["video_type"],
            )
        if action == "list_videos":
            self._require_parameters(action, parameters, allowed=frozenset())
            return self.list_videos()
        if action == "find_session_workspace":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"date", "act", "video_type", "text", "search_root"}),
            )
            for name in ("date", "act", "video_type", "text", "search_root"):
                if name in parameters and parameters[name] is not None and not isinstance(parameters[name], str):
                    raise ProtocolError(f"{name} must be a string or null")
            return self.find_session_workspace(
                date=parameters.get("date"),
                act=parameters.get("act"),
                video_type=parameters.get("video_type"),
                text=parameters.get("text"),
                search_root=parameters.get("search_root"),
            )
        if action == "list_search_directory":
            self._require_parameters(
                action, parameters, allowed=frozenset({"remote_path"})
            )
            remote_path = parameters.get("remote_path")
            if remote_path is not None and not isinstance(remote_path, str):
                raise ProtocolError("remote_path must be a string or null")
            return self.list_search_directory(remote_path)
        if action == "list_session_browser":
            self._require_parameters(
                action, parameters, allowed=frozenset({"remote_path"})
            )
            remote_path = parameters.get("remote_path")
            if remote_path is not None and not isinstance(remote_path, str):
                raise ProtocolError("remote_path must be a string or null")
            return self.list_session_browser(remote_path)
        if action == "pipeline_queue":
            self._require_parameters(action, parameters, allowed=frozenset())
            return self.pipeline_queue()
        if action in {"review_video_setup", "generate_review_still"}:
            self._require_parameters(
                action, parameters, allowed=frozenset({"video_path"}),
                required=frozenset({"video_path"}),
            )
            if not isinstance(parameters["video_path"], str):
                raise ProtocolError("video_path must be a string")
            if action == "review_video_setup":
                return self.review_video_setup(video_path=parameters["video_path"])
            return self.generate_review_still(video_path=parameters["video_path"])
        if action == "approve_video_setup":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"video_path", "video_type", "cell_labels", "toml_attachments"}),
                required=frozenset({"video_path", "video_type", "cell_labels", "toml_attachments"}),
            )
            if not isinstance(parameters["video_path"], str) or not isinstance(parameters["video_type"], str):
                raise ProtocolError("video_path and video_type must be strings")
            if not isinstance(parameters["cell_labels"], list) or any(not isinstance(value, str) for value in parameters["cell_labels"]):
                raise ProtocolError("cell_labels must be a list of strings")
            attachments = parameters["toml_attachments"]
            if not isinstance(attachments, list) or any(
                not isinstance(value, dict)
                or set(value) != {"cell_label", "toml_path"}
                or not isinstance(value["cell_label"], str)
                or not isinstance(value["toml_path"], str)
                for value in attachments
            ):
                raise ProtocolError("toml_attachments must contain cell_label and toml_path strings")
            return self.approve_video_setup(
                video_path=parameters["video_path"], video_type=parameters["video_type"],
                cell_labels=parameters["cell_labels"], toml_attachments=attachments,
            )
        if action == "scan_files":
            self._require_parameters(action, parameters, allowed=frozenset())
            return self.scan_files()
        if action == "list_discoveries":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"file_kind"}),
            )
            file_kind = parameters.get("file_kind")
            if file_kind is not None and not isinstance(file_kind, str):
                raise ProtocolError("file_kind must be a string or null")
            return self.list_file_discoveries(file_kind=file_kind)
        if action in {"get_still_status", "generate_still"}:
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"video_id"}),
                required=frozenset({"video_id"}),
            )
            video_id = parameters["video_id"]
            if not isinstance(video_id, str):
                raise ProtocolError("video_id must be a string")
            if action == "get_still_status":
                return self.get_still_status(video_id=video_id)
            return self.generate_still(video_id=video_id)
        if action == "export_videos":
            self._require_parameters(action, parameters, allowed=frozenset())
            return self.export_videos()
        if action == "list_tracking_targets":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"video_id", "include_voided"}),
            )
            video_id = parameters.get("video_id")
            if video_id is not None and not isinstance(video_id, str):
                raise ProtocolError("video_id must be a string or null")
            include_voided = parameters.get("include_voided", False)
            if not isinstance(include_voided, bool):
                raise ProtocolError("include_voided must be a boolean")
            return self.list_targets(
                video_id=video_id, include_voided=include_voided
            )
        if action == "unregister_video":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"video_id", "reason"}),
                required=frozenset({"video_id", "reason"}),
            )
            if not isinstance(parameters["video_id"], str):
                raise ProtocolError("video_id must be a string")
            if not isinstance(parameters["reason"], str):
                raise ProtocolError("reason must be a string")
            return self.unregister_registered_video(
                video_id=parameters["video_id"], reason=parameters["reason"]
            )
        if action in {"void_tracking_targets", "restore_tracking_targets"}:
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"tracking_target_ids", "reason"}),
                required=frozenset({"tracking_target_ids", "reason"}),
            )
            target_ids = parameters["tracking_target_ids"]
            reason = parameters["reason"]
            if not isinstance(target_ids, list) or any(
                not isinstance(value, str) for value in target_ids
            ):
                raise ProtocolError("tracking_target_ids must be a list of strings")
            if not isinstance(reason, str):
                raise ProtocolError("reason must be a string")
            if action == "void_tracking_targets":
                return self.void_targets(
                    tracking_target_ids=target_ids, reason=reason
                )
            return self.restore_targets(
                tracking_target_ids=target_ids, reason=reason
            )
        if action == "create_tracking_targets":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset(
                    {"video_id", "cell_labels", "analysis_type"}
                ),
                required=frozenset(
                    {"video_id", "cell_labels", "analysis_type"}
                ),
            )
            video_id = parameters["video_id"]
            cell_labels = parameters["cell_labels"]
            analysis_type = parameters["analysis_type"]
            if not isinstance(video_id, str):
                raise ProtocolError("video_id must be a string")
            if not isinstance(cell_labels, list) or any(
                not isinstance(value, str) for value in cell_labels
            ):
                raise ProtocolError("cell_labels must be a list of strings")
            if not isinstance(analysis_type, str):
                raise ProtocolError("analysis_type must be a string")
            return self.create_targets(
                video_id=video_id,
                cell_labels=cell_labels,
                analysis_type=analysis_type,
            )
        if action == "export_tracking_targets":
            self._require_parameters(action, parameters, allowed=frozenset())
            return self.export_targets()
        if action == "prepare_toml_upload":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"filename"}),
                required=frozenset({"filename"}),
            )
            if not isinstance(parameters["filename"], str):
                raise ProtocolError("filename must be a string")
            return self.prepare_toml_upload(filename=parameters["filename"])
        if action == "inspect_toml":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"toml_path"}),
                required=frozenset({"toml_path"}),
            )
            if not isinstance(parameters["toml_path"], str):
                raise ProtocolError("toml_path must be a string")
            return self.inspect_toml(toml_path=parameters["toml_path"])
        if action == "attach_toml":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset(
                    {"toml_path", "tracking_target_id"}
                ),
                required=frozenset(
                    {"toml_path", "tracking_target_id"}
                ),
            )
            if not isinstance(parameters["toml_path"], str):
                raise ProtocolError("toml_path must be a string")
            if not isinstance(parameters["tracking_target_id"], str):
                raise ProtocolError("tracking_target_id must be a string")
            return self.attach_toml(
                toml_path=parameters["toml_path"],
                tracking_target_id=parameters["tracking_target_id"],
            )
        if action == "list_toml_versions":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"tracking_target_id"}),
            )
            target_id = parameters.get("tracking_target_id")
            if target_id is not None and not isinstance(target_id, str):
                raise ProtocolError(
                    "tracking_target_id must be a string or null"
                )
            return self.list_tomls(tracking_target_id=target_id)
        if action in {"launch_idtracker_run", "retry_idtracker_run"}:
            allowed = {"tracking_target_id"}
            required = {"tracking_target_id"}
            if action == "retry_idtracker_run":
                allowed.add("retry_of_idtracker_run_id")
                required.add("retry_of_idtracker_run_id")
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset(allowed),
                required=frozenset(required),
            )
            if not isinstance(parameters["tracking_target_id"], str):
                raise ProtocolError("tracking_target_id must be a string")
            retry_of = parameters.get("retry_of_idtracker_run_id")
            if retry_of is not None and not isinstance(retry_of, str):
                raise ProtocolError(
                    "retry_of_idtracker_run_id must be a string"
                )
            return self.launch_idtracker_run(
                tracking_target_id=parameters["tracking_target_id"],
                retry_of_idtracker_run_id=retry_of,
            )
        if action == "list_idtracker_runs":
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"tracking_target_id"}),
            )
            target_id = parameters.get("tracking_target_id")
            if target_id is not None and not isinstance(target_id, str):
                raise ProtocolError(
                    "tracking_target_id must be a string or null"
                )
            return self.list_runs(tracking_target_id=target_id)
        if action == "export_idtracker_runs":
            self._require_parameters(
                action, parameters, allowed=frozenset()
            )
            return self.export_runs()
        if action in {"refresh_idtracker_run", "cancel_idtracker_run"}:
            self._require_parameters(
                action,
                parameters,
                allowed=frozenset({"idtracker_run_id"}),
                required=frozenset({"idtracker_run_id"}),
            )
            run_id = parameters["idtracker_run_id"]
            if not isinstance(run_id, str):
                raise ProtocolError("idtracker_run_id must be a string")
            if action == "refresh_idtracker_run":
                return self.refresh_idtracker_run(
                    idtracker_run_id=run_id
                )
            return self.cancel_idtracker_run(idtracker_run_id=run_id)
        if action == "scan_existing_data":
            self._require_parameters(
                action, parameters, allowed=frozenset()
            )
            return self.scan_legacy_data()
        if action == "list_legacy_reviews":
            self._require_parameters(
                action, parameters, allowed=frozenset()
            )
            return self.list_legacy_reviews()
        if action == "export_legacy_review_reports":
            self._require_parameters(
                action, parameters, allowed=frozenset()
            )
            return self.export_legacy_reports()
        raise ProtocolError(f"unsupported action: {action}")

    @staticmethod
    def _require_parameters(
        action: str,
        parameters: dict[str, Any],
        *,
        allowed: frozenset[str],
        required: frozenset[str] = frozenset(),
    ) -> None:
        unexpected = set(parameters) - allowed
        if unexpected:
            raise ProtocolError(
                f"unexpected parameters for {action}: "
                + ", ".join(sorted(unexpected))
            )
        missing = required - set(parameters)
        if missing:
            raise ProtocolError(
                f"missing parameters for {action}: "
                + ", ".join(sorted(missing))
            )


def handle_request(
    backend: FirebirdBackend,
    request: object,
) -> dict[str, Any]:
    """Validate one request and return a stable JSON response envelope."""

    request_id: object = None
    action: object = None
    try:
        if not isinstance(request, dict):
            raise ProtocolError("request must be a JSON object")
        request_id = request.get("request_id")
        protocol_version = request.get("protocol_version")
        if protocol_version != PROTOCOL_VERSION:
            raise ProtocolError(
                "protocol version mismatch: "
                f"client={protocol_version!r}, server={PROTOCOL_VERSION}"
            )
        action = request.get("action")
        if not isinstance(action, str) or not action:
            raise ProtocolError("action must be a non-empty string")
        parameters = request.get("parameters", {})
        if not isinstance(parameters, dict):
            raise ProtocolError("parameters must be a JSON object")
        data = backend.dispatch(action, parameters)
        return {
            "ok": True,
            "protocol_version": PROTOCOL_VERSION,
            "request_id": request_id,
            "action": action,
            "data": data,
        }
    except ProtocolError as error:
        code = "PROTOCOL_ERROR"
        error_message = str(error)
    except ConfigurationError as error:
        code = "PATH_OR_CONFIGURATION_ERROR"
        error_message = str(error)
    except RegistryLockTimeout as error:
        code = "REGISTRY_BUSY"
        error_message = str(error)
    except (StillGenerationError, ValueError) as error:
        code = "ACTION_ERROR"
        error_message = str(error)
    except (OSError, sqlite3.Error) as error:
        code = "BACKEND_ERROR"
        error_message = str(error)
    return {
        "ok": False,
        "protocol_version": PROTOCOL_VERSION,
        "request_id": request_id,
        "action": action,
        "error": {"code": code, "message": error_message},
    }


def dry_run_checks(config: FirebirdBackendConfig) -> dict[str, Any]:
    """Inspect deployment prerequisites without creating or modifying files."""

    if os.path.sep in config.ffmpeg_executable:
        ffmpeg_found = (
            Path(config.ffmpeg_executable).is_file()
            and os.access(config.ffmpeg_executable, os.X_OK)
        )
    else:
        ffmpeg_found = shutil.which(config.ffmpeg_executable) is not None
    scheduler_adapter_found = (
        None
        if config.idtracker_scheduler_adapter is None
        else (
            Path(config.idtracker_scheduler_adapter).is_file()
            and os.access(config.idtracker_scheduler_adapter, os.X_OK)
        )
    )
    prefect_installed = prefect_environment_status()["installed"]

    checks = {
        "registry_root_exists": config.registry_root.is_dir(),
        "registry_parent_exists": config.registry_root.parent.is_dir(),
        "all_discovery_roots_exist": all(
            root.is_dir() for root in config.discovery_roots
        ),
        "all_legacy_roots_exist": all(
            root.is_dir() for root in config.existing_data_roots
        ),
        "ffmpeg_found": ffmpeg_found,
        "scheduler_adapter_configured": (
            config.idtracker_scheduler_adapter is not None
        ),
        "scheduler_adapter_found": scheduler_adapter_found,
        "prefect_installed": prefect_installed,
        "database_exists": config.database_path.is_file(),
    }
    return {
        "ok": all(
            checks[name]
            for name in (
                "registry_parent_exists",
                "all_discovery_roots_exist",
                "all_legacy_roots_exist",
                "ffmpeg_found",
            )
        )
        and scheduler_adapter_found is not False
        and (
            config.idtracker_scheduler_adapter is None
            or prefect_installed
        ),
        "protocol_version": PROTOCOL_VERSION,
        "checks": checks,
        "database_path": str(config.database_path),
        "lock_path": str(config.lock_path),
        "warning": (
            "This dry run cannot prove network-filesystem locking safety. "
            "Confirm the fixed Firebird host and single-writer design before "
            "creating real registry data."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    """Run one JSON request or a read-only deployment dry run."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="backend JSON config")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--request",
        action="store_true",
        help="read one JSON request from stdin and write one JSON response",
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="check configuration without creating files",
    )
    args = parser.parse_args(argv)

    try:
        config = FirebirdBackendConfig.from_json_file(args.config)
        if args.dry_run:
            result = dry_run_checks(config)
            print(json.dumps(result, sort_keys=True))
            return 0 if result["ok"] else 1

        try:
            request = json.load(sys.stdin)
        except json.JSONDecodeError as error:
            response = {
                "ok": False,
                "protocol_version": PROTOCOL_VERSION,
                "request_id": None,
                "action": None,
                "error": {
                    "code": "INVALID_JSON",
                    "message": str(error),
                },
            }
        else:
            response = handle_request(FirebirdBackend(config), request)
        print(json.dumps(response, sort_keys=True))
        return 0 if response["ok"] else 2
    except ConfigurationError as error:
        print(
            json.dumps(
                {
                    "ok": False,
                    "protocol_version": PROTOCOL_VERSION,
                    "error": {
                        "code": "CONFIGURATION_ERROR",
                        "message": str(error),
                    },
                },
                sort_keys=True,
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
