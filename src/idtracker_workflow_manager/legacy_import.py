"""Read-only legacy inventory with conservative identity review records."""

from __future__ import annotations

import ast
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Iterable
import uuid

from .firebird_config import FirebirdBackendConfig
from .registry import (
    DuplicateTrackingTargetError,
    connect_database,
    create_tracking_target,
    initialize_database,
)
from .toml_workflow import sha256_path, suggest_target_matches


_LEGACY_NAMESPACE = uuid.UUID("637d4b50-b591-49f6-8ea7-468a07a7fc2f")
_PARTIAL_SUFFIXES = (
    ".crdownload",
    ".download",
    ".part",
    ".partial",
    ".tmp",
)
_MANIFEST_NAMES = frozenset(
    {"globus_manifest.json", "transfer_manifest.json"}
)
_TRAJECTORY_NAMES = frozenset(
    {
        "trajectories.npy",
        "trajectories_wo_gaps.npy",
        "trajectories.csv",
        "trajectories.h5",
        "trajectories.hdf5",
    }
)
_SESSION_LINK_NAMES = frozenset({"session_link.txt", "session_path.txt"})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ANALYSIS_TYPES = frozenset({"ba", "fight", "other", "unknown"})
_TOML_IDENTITY_KEYS = (
    "tracking_target_id",
    "video_paths",
    "video_path",
    "videos",
    "video",
    "video_file",
    "cell_label",
    "cell",
    "analysis_type",
    "video_type",
)
_MAX_METADATA_BYTES = 10 * 1024 * 1024

ORPHAN_EXPORT_COLUMNS = (
    "orphan_session_id",
    "session_path",
    "run_metadata_path",
    "session_json_path",
    "session_link_path",
    "trajectory_paths_json",
    "orphan_reason",
    "suggested_tracking_target_id",
    "evidence_summary_json",
    "review_status",
    "first_seen_at",
    "last_seen_at",
)

TOML_REVIEW_EXPORT_COLUMNS = (
    "toml_review_id",
    "toml_path",
    "toml_hash",
    "suggested_tracking_target_id",
    "suggested_video_id",
    "suggested_cell_label",
    "suggested_analysis_type",
    "evidence_level",
    "evidence_summary_json",
    "review_status",
    "draft_tracking_target_id",
    "first_seen_at",
    "last_seen_at",
)

DUPLICATE_EXPORT_COLUMNS = (
    "duplicate_candidate_id",
    "evidence_kind",
    "evidence_value",
    "paths_json",
    "candidate_count",
    "review_status",
    "created_at",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS legacy_scan_runs (
    legacy_scan_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    authenticated_user TEXT NOT NULL,
    roots_json TEXT NOT NULL,
    files_seen INTEGER NOT NULL,
    issue_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS legacy_inventory (
    legacy_item_id TEXT PRIMARY KEY,
    canonical_path TEXT NOT NULL UNIQUE,
    item_kind TEXT NOT NULL,
    exists_on_scan INTEGER NOT NULL CHECK (exists_on_scan IN (0, 1)),
    size_bytes INTEGER,
    mtime_ns INTEGER,
    content_hash TEXT,
    supplied_checksum TEXT,
    stable_source_id TEXT,
    provenance_path TEXT,
    registered_video_id TEXT,
    stable_observation_count INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    FOREIGN KEY (registered_video_id) REFERENCES videos(video_id)
);

CREATE TABLE IF NOT EXISTS legacy_scan_issues (
    legacy_issue_id INTEGER PRIMARY KEY AUTOINCREMENT,
    legacy_scan_id TEXT NOT NULL,
    canonical_path TEXT,
    issue_reason TEXT NOT NULL,
    issue_detail TEXT,
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (legacy_scan_id) REFERENCES legacy_scan_runs(legacy_scan_id)
);

CREATE TABLE IF NOT EXISTS toml_identity_reviews (
    toml_review_id TEXT PRIMARY KEY,
    toml_path TEXT NOT NULL,
    toml_hash TEXT NOT NULL,
    suggested_tracking_target_id TEXT,
    suggested_video_id TEXT,
    suggested_cell_label TEXT,
    suggested_analysis_type TEXT,
    evidence_level TEXT NOT NULL,
    evidence_summary_json TEXT NOT NULL,
    review_status TEXT NOT NULL,
    draft_tracking_target_id TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    UNIQUE (toml_path, toml_hash),
    FOREIGN KEY (suggested_video_id) REFERENCES videos(video_id),
    FOREIGN KEY (draft_tracking_target_id)
        REFERENCES tracking_targets(tracking_target_id)
);

CREATE TABLE IF NOT EXISTS orphan_sessions (
    orphan_session_id TEXT PRIMARY KEY,
    session_path TEXT NOT NULL UNIQUE,
    run_metadata_path TEXT,
    session_json_path TEXT,
    session_link_path TEXT,
    trajectory_paths_json TEXT NOT NULL,
    orphan_reason TEXT NOT NULL,
    suggested_tracking_target_id TEXT,
    evidence_summary_json TEXT NOT NULL,
    review_status TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS legacy_duplicate_candidates (
    duplicate_candidate_id TEXT PRIMARY KEY,
    evidence_kind TEXT NOT NULL,
    evidence_value TEXT NOT NULL,
    paths_json TEXT NOT NULL,
    candidate_count INTEGER NOT NULL,
    review_status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (evidence_kind, evidence_value)
);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stable_id(prefix: str, value: str) -> str:
    return f"{prefix}_{uuid.uuid5(_LEGACY_NAMESPACE, value).hex}"


def initialize_legacy_schema(database_path: str | Path) -> None:
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        connection.executescript(_SCHEMA)


def _inside_roots(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def _classify(path: Path, config: FirebirdBackendConfig) -> str | None:
    lowered = path.name.lower()
    if path.suffix.lower() in config.video_extensions:
        return "video"
    if path.suffix.lower() == ".toml":
        return "toml"
    if lowered == "run_metadata.json":
        return "run_metadata"
    if lowered == "session.json":
        return "session_metadata"
    if lowered in _TRAJECTORY_NAMES:
        return "trajectory"
    if lowered in _SESSION_LINK_NAMES:
        return "session_link"
    if lowered in _MANIFEST_NAMES or lowered.endswith(".manifest.json"):
        return "transfer_manifest"
    if lowered.endswith(".metadata.json"):
        return "metadata_sidecar"
    return None


def _read_json(path: Path) -> Any:
    if path.stat().st_size > _MAX_METADATA_BYTES:
        raise ValueError("metadata JSON exceeds the 10 MiB safety limit")
    return json.loads(path.read_text(encoding="utf-8"))


def _json_strings(value: Any) -> list[str]:
    strings: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            strings.append(str(key))
            strings.extend(_json_strings(child))
    elif isinstance(value, list):
        for child in value:
            strings.extend(_json_strings(child))
    elif isinstance(value, str):
        strings.append(value)
    return strings


def _find_json_value(value: Any, keys: set[str]) -> str | None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key.casefold() in keys and isinstance(child, str):
                normalized = child.strip()
                if normalized:
                    return normalized
        for child in value.values():
            found = _find_json_value(child, keys)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_json_value(child, keys)
            if found is not None:
                return found
    return None


def _strip_toml_comments(value: str) -> str:
    quote: str | None = None
    escaped = False
    in_comment = False
    retained: list[str] = []
    for character in value:
        if in_comment:
            if character == "\n":
                in_comment = False
                retained.append(character)
            continue
        if escaped:
            retained.append(character)
            escaped = False
            continue
        if character == "\\" and quote == '"':
            retained.append(character)
            escaped = True
            continue
        if character in {'"', "'"}:
            if quote == character:
                quote = None
            elif quote is None:
                quote = character
            retained.append(character)
            continue
        if character == "#" and quote is None:
            in_comment = True
            continue
        retained.append(character)
    return "".join(retained)


def _extract_toml_assignment(text: str, key: str) -> str | None:
    match = re.search(rf"(?m)^\s*{re.escape(key)}\s*=\s*", text)
    if match is None:
        return None
    start = match.end()
    quote: str | None = None
    escaped = False
    square_depth = 0
    curly_depth = 0
    index = start
    while index < len(text):
        character = text[index]
        if escaped:
            escaped = False
        elif character == "\\" and quote == '"':
            escaped = True
        elif character in {'"', "'"}:
            if quote == character:
                quote = None
            elif quote is None:
                quote = character
        elif quote is None:
            if character == "[":
                square_depth += 1
            elif character == "]":
                square_depth = max(0, square_depth - 1)
            elif character == "{":
                curly_depth += 1
            elif character == "}":
                curly_depth = max(0, curly_depth - 1)
            elif (
                character == "\n"
                and square_depth == 0
                and curly_depth == 0
            ):
                break
        index += 1
    return text[start:index].strip().rstrip(",").strip()


def _toml_metadata(path: Path) -> dict[str, Any]:
    """Extract only known identity assignments, including multiline arrays."""

    text = _strip_toml_comments(path.read_text(encoding="utf-8"))
    result: dict[str, Any] = {}
    for key in _TOML_IDENTITY_KEYS:
        value_text = _extract_toml_assignment(text, key)
        if value_text is None:
            continue
        try:
            value = ast.literal_eval(value_text)
        except (SyntaxError, ValueError):
            continue
        if isinstance(value, str) and value.strip():
            result[key] = value.strip()
        elif isinstance(value, (list, tuple)):
            strings = [
                item.strip()
                for item in value
                if isinstance(item, str) and item.strip()
            ]
            if strings:
                result[key] = strings
    return result


def _scalar_string(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _first_string(value: object) -> str | None:
    scalar = _scalar_string(value)
    if scalar is not None:
        return scalar
    if isinstance(value, (list, tuple)):
        return next(
            (
                item.strip()
                for item in value
                if isinstance(item, str) and item.strip()
            ),
            None,
        )
    return None


def _adjacent_sidecar(path: Path) -> tuple[Path | None, dict[str, Any] | None]:
    candidates = (
        path.with_suffix(".metadata.json"),
        Path(f"{path}.metadata.json"),
    )
    for candidate in candidates:
        if candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            value = _read_json(candidate)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(value, dict):
            return candidate.resolve(strict=True), value
    return None, None


def _normalize_checksum(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if normalized.startswith("sha256:"):
        normalized = normalized.split(":", 1)[1].strip()
    return normalized if _SHA256.fullmatch(normalized) else None


def _manifest_entries(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        files = value.get("files")
        if isinstance(files, list):
            for entry in files:
                if isinstance(entry, dict):
                    yield entry
        elif any(
            key in value
            for key in ("path", "file_path", "relative_path", "filename")
        ):
            yield value
    elif isinstance(value, list):
        for entry in value:
            if isinstance(entry, dict):
                yield entry


def _manifest_path(
    entry: dict[str, Any],
    *,
    manifest_path: Path,
    roots: tuple[Path, ...],
) -> Path | None:
    raw_path = next(
        (
            entry.get(key)
            for key in ("path", "file_path", "relative_path", "filename")
            if isinstance(entry.get(key), str) and entry.get(key).strip()
        ),
        None,
    )
    if raw_path is None:
        return None
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = manifest_path.parent / candidate
    candidate = candidate.resolve(strict=False)
    return candidate if _inside_roots(candidate, roots) else None


def _upsert_inventory(
    connection: sqlite3.Connection,
    *,
    path: Path,
    item_kind: str,
    timestamp: str,
    exists_on_scan: bool,
    size_bytes: int | None = None,
    mtime_ns: int | None = None,
    content_hash: str | None = None,
    supplied_checksum: str | None = None,
    stable_source_id: str | None = None,
    provenance_path: str | None = None,
    stable_observation_count: int | None = None,
) -> None:
    registered = connection.execute(
        "SELECT video_id FROM videos WHERE video_path = ?",
        (str(path),),
    ).fetchone()
    connection.execute(
        """
        INSERT INTO legacy_inventory (
            legacy_item_id, canonical_path, item_kind, exists_on_scan,
            size_bytes, mtime_ns, content_hash, supplied_checksum,
            stable_source_id, provenance_path, registered_video_id,
            stable_observation_count, first_seen_at, last_seen_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(canonical_path) DO UPDATE SET
            item_kind = excluded.item_kind,
            exists_on_scan = excluded.exists_on_scan,
            size_bytes = COALESCE(excluded.size_bytes, size_bytes),
            mtime_ns = COALESCE(excluded.mtime_ns, mtime_ns),
            content_hash = COALESCE(excluded.content_hash, content_hash),
            supplied_checksum = COALESCE(
                excluded.supplied_checksum, supplied_checksum
            ),
            stable_source_id = COALESCE(
                excluded.stable_source_id, stable_source_id
            ),
            provenance_path = COALESCE(
                excluded.provenance_path, provenance_path
            ),
            registered_video_id = COALESCE(
                excluded.registered_video_id, registered_video_id
            ),
            stable_observation_count = CASE
                WHEN excluded.stable_observation_count > 0
                THEN excluded.stable_observation_count
                ELSE stable_observation_count
            END,
            last_seen_at = excluded.last_seen_at
        """,
        (
            _stable_id("legacy", str(path)),
            str(path),
            item_kind,
            int(exists_on_scan),
            size_bytes,
            mtime_ns,
            content_hash,
            supplied_checksum,
            stable_source_id,
            provenance_path,
            registered["video_id"] if registered is not None else None,
            stable_observation_count or 0,
            timestamp,
            timestamp,
        ),
    )


def _record_issue(
    connection: sqlite3.Connection,
    *,
    scan_id: str,
    path: Path | None,
    reason: str,
    detail: str | None,
    timestamp: str,
) -> None:
    connection.execute(
        """
        INSERT INTO legacy_scan_issues (
            legacy_scan_id, canonical_path, issue_reason,
            issue_detail, recorded_at
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            scan_id,
            str(path) if path is not None else None,
            reason,
            detail,
            timestamp,
        ),
    )


def _registered_state(
    connection: sqlite3.Connection,
) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
    videos = connection.execute(
        "SELECT * FROM videos ORDER BY video_path"
    ).fetchall()
    targets = connection.execute(
        "SELECT * FROM tracking_targets ORDER BY tracking_target_id"
    ).fetchall()
    return videos, targets


def _canonical_metadata_video(
    raw: str | None,
    videos: list[sqlite3.Row],
) -> sqlite3.Row | None:
    if raw is None:
        return None
    candidate = Path(raw).expanduser()
    canonical = str(candidate.resolve(strict=False)) if candidate.is_absolute() else raw
    matches = [
        video
        for video in videos
        if raw == video["video_path"] or canonical == video["video_path"]
    ]
    return matches[0] if len(matches) == 1 else None


def _review_toml(
    database_path: str | Path,
    *,
    path: Path,
    authenticated_user: str,
    timestamp: str,
) -> None:
    toml_hash = sha256_path(path)
    metadata = _toml_metadata(path)
    sidecar_path, sidecar = _adjacent_sidecar(path)
    with connect_database(database_path) as connection:
        videos, targets = _registered_state(connection)

    explicit_target_id = None
    if sidecar is not None:
        explicit_target_id = _find_json_value(
            sidecar, {"tracking_target_id"}
        )
    explicit_target_id = explicit_target_id or _scalar_string(
        metadata.get("tracking_target_id")
    )
    existing_target = next(
        (
            target
            for target in targets
            if target["tracking_target_id"] == explicit_target_id
        ),
        None,
    )

    video_path = (
        _find_json_value(sidecar, {"video_path", "video"})
        if sidecar is not None
        else None
    )
    video_path = video_path or next(
        (
            value
            for key in (
                "video_paths",
                "video_path",
                "videos",
                "video",
                "video_file",
            )
            if (value := _first_string(metadata.get(key))) is not None
        ),
        None,
    )
    video = _canonical_metadata_video(video_path, videos)
    cell = (
        _find_json_value(sidecar, {"cell_label", "cell"})
        if sidecar is not None
        else None
    )
    cell = (
        cell
        or _scalar_string(metadata.get("cell_label"))
        or _scalar_string(metadata.get("cell"))
    )
    analysis = (
        _find_json_value(sidecar, {"analysis_type", "video_type"})
        if sidecar is not None
        else None
    )
    analysis = (
        analysis
        or _scalar_string(metadata.get("analysis_type"))
        or _scalar_string(metadata.get("video_type"))
    )
    if cell is not None:
        cell = cell.strip().upper()
    if analysis is not None:
        analysis = analysis.strip().lower()
    metadata_conflicts: list[str] = []
    if existing_target is not None:
        if video_path is not None:
            raw_video_path = Path(video_path).expanduser()
            canonical_video_path = (
                str(raw_video_path.resolve(strict=False))
                if raw_video_path.is_absolute()
                else video_path
            )
            if canonical_video_path != existing_target["video_path"]:
                metadata_conflicts.append("video_path")
        if cell and cell != existing_target["cell_label"]:
            metadata_conflicts.append("cell_label")
        if analysis and analysis != existing_target["analysis_type"]:
            metadata_conflicts.append("analysis_type")

    evidence: list[str] = []
    review_status = "NEEDS_HUMAN_IDENTITY_REVIEW"
    evidence_level = "INSUFFICIENT_METADATA"
    suggested_target_id = None
    draft_target_id = None

    if existing_target is not None and metadata_conflicts:
        suggested_target_id = existing_target["tracking_target_id"]
        evidence_level = "CONFLICTING_EXPLICIT_TARGET_METADATA"
        evidence.append(
            "explicit target ID conflicts with: "
            + ", ".join(metadata_conflicts)
        )
    elif existing_target is not None:
        suggested_target_id = existing_target["tracking_target_id"]
        video = next(
            item for item in videos if item["video_id"] == existing_target["video_id"]
        )
        cell = existing_target["cell_label"]
        analysis = existing_target["analysis_type"]
        review_status = "EXISTING_TARGET_IDENTIFIED"
        evidence_level = (
            "EXACT_SIDECAR_TARGET_ID"
            if sidecar_path is not None
            else "EXACT_TOML_TARGET_ID"
        )
        evidence.append(f"exact tracking_target_id: {suggested_target_id}")
    elif explicit_target_id:
        evidence_level = "UNKNOWN_EXPLICIT_TARGET_ID"
        evidence.append(
            "explicit tracking_target_id is not present in the registry: "
            f"{explicit_target_id}"
        )
    elif (
        video is not None
        and cell
        and analysis in _ANALYSIS_TYPES
    ):
        matching_target = next(
            (
                target
                for target in targets
                if target["video_id"] == video["video_id"]
                and target["cell_label"] == cell
                and target["analysis_type"] == analysis
            ),
            None,
        )
        if matching_target is not None:
            suggested_target_id = matching_target["tracking_target_id"]
            if (
                matching_target["target_status"]
                == "DRAFT_NEEDS_HUMAN_CONFIRMATION"
            ):
                draft_target_id = matching_target["tracking_target_id"]
                review_status = "DRAFT_TARGET_CREATED"
            else:
                review_status = "EXISTING_TARGET_IDENTIFIED"
            evidence_level = "EXACT_VIDEO_CELL_ANALYSIS_METADATA"
        else:
            try:
                draft = create_tracking_target(
                    database_path,
                    video["video_id"],
                    cell,
                    analysis,
                    created_by=authenticated_user,
                    target_source="legacy_import_exact_metadata",
                    target_status="DRAFT_NEEDS_HUMAN_CONFIRMATION",
                    notes=(
                        "Drafted from exact legacy TOML metadata; "
                        f"source={path}; sha256={toml_hash}"
                    ),
                )
            except DuplicateTrackingTargetError:
                with connect_database(database_path) as connection:
                    draft = connection.execute(
                        """
                        SELECT * FROM tracking_targets
                        WHERE video_id = ? AND cell_label = ?
                          AND analysis_type = ?
                        """,
                        (video["video_id"], cell, analysis),
                    ).fetchone()
                assert draft is not None
            draft_target_id = draft["tracking_target_id"]
            suggested_target_id = draft_target_id
            review_status = "DRAFT_TARGET_CREATED"
            evidence_level = "EXACT_VIDEO_CELL_ANALYSIS_METADATA"
        evidence.append("exact registered video path plus explicit cell/analysis")
    else:
        suggestions = suggest_target_matches(database_path, path)
        if suggestions:
            first = suggestions[0]
            suggested_target_id = first["tracking_target_id"]
            evidence_level = first["match_confidence"]
            evidence.append(first["match_evidence"])
        if video_path:
            evidence.append(f"unresolved video metadata: {video_path}")
        if cell:
            evidence.append(f"provisional cell metadata: {cell}")
        if analysis:
            evidence.append(f"provisional analysis metadata: {analysis}")

    review_id = _stable_id("tomlreview", f"{path}\x1f{toml_hash}")
    with connect_database(database_path) as connection:
        connection.execute(
            """
            INSERT INTO toml_identity_reviews (
                toml_review_id, toml_path, toml_hash,
                suggested_tracking_target_id, suggested_video_id,
                suggested_cell_label, suggested_analysis_type,
                evidence_level, evidence_summary_json, review_status,
                draft_tracking_target_id, first_seen_at, last_seen_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(toml_path, toml_hash) DO UPDATE SET
                suggested_tracking_target_id =
                    excluded.suggested_tracking_target_id,
                suggested_video_id = excluded.suggested_video_id,
                suggested_cell_label = excluded.suggested_cell_label,
                suggested_analysis_type = excluded.suggested_analysis_type,
                evidence_level = excluded.evidence_level,
                evidence_summary_json = excluded.evidence_summary_json,
                review_status = excluded.review_status,
                draft_tracking_target_id = COALESCE(
                    excluded.draft_tracking_target_id,
                    draft_tracking_target_id
                ),
                last_seen_at = excluded.last_seen_at
            """,
            (
                review_id,
                str(path),
                toml_hash,
                suggested_target_id,
                video["video_id"] if video is not None else None,
                cell,
                analysis,
                evidence_level,
                json.dumps(evidence, sort_keys=True),
                review_status,
                draft_target_id,
                timestamp,
                timestamp,
            ),
        )


def _session_root(path: Path, item_kind: str) -> Path:
    if item_kind == "trajectory":
        candidates = (path.parent, *path.parents[1:5])
        for candidate in candidates:
            if (candidate / "session.json").is_file():
                return candidate
        if path.parent.name.casefold() in {"trajectory", "trajectories"}:
            return path.parent.parent
    return path.parent


def _review_sessions(
    database_path: str | Path,
    session_files: dict[Path, list[tuple[str, Path]]],
    *,
    timestamp: str,
) -> None:
    with connect_database(database_path) as connection:
        _, targets = _registered_state(connection)
    target_ids = {row["tracking_target_id"] for row in targets}

    for session_path, files in sorted(
        session_files.items(), key=lambda item: str(item[0])
    ):
        run_metadata = next(
            (path for kind, path in files if kind == "run_metadata"),
            None,
        )
        session_json = next(
            (path for kind, path in files if kind == "session_metadata"),
            None,
        )
        session_link = next(
            (path for kind, path in files if kind == "session_link"),
            None,
        )
        trajectories = sorted(
            path for kind, path in files if kind == "trajectory"
        )
        strings: list[str] = []
        metadata_values: list[Any] = []
        evidence: list[str] = []
        for metadata_path in (run_metadata, session_json):
            if metadata_path is None:
                continue
            try:
                value = _read_json(metadata_path)
            except (OSError, ValueError, json.JSONDecodeError) as error:
                evidence.append(f"{metadata_path.name} unreadable: {error}")
                continue
            metadata_values.append(value)
            strings.extend(_json_strings(value))
        matched_ids = sorted(set(strings) & target_ids)
        if len(matched_ids) == 1:
            suggested_target_id = matched_ids[0]
            review_status = "LINKED_BY_EXACT_METADATA"
            reason = "exact tracking_target_id found in session metadata"
        elif len(matched_ids) > 1:
            suggested_target_id = None
            review_status = "UNRESOLVED"
            reason = "multiple tracking_target_id values found in metadata"
        else:
            video_path = next(
                (
                    _find_json_value(value, {"video_path", "video"})
                    for value in metadata_values
                    if _find_json_value(
                        value, {"video_path", "video"}
                    )
                ),
                None,
            )
            cell = next(
                (
                    _find_json_value(value, {"cell_label", "cell"})
                    for value in metadata_values
                    if _find_json_value(value, {"cell_label", "cell"})
                ),
                None,
            )
            analysis = next(
                (
                    _find_json_value(
                        value, {"analysis_type", "video_type"}
                    )
                    for value in metadata_values
                    if _find_json_value(
                        value, {"analysis_type", "video_type"}
                    )
                ),
                None,
            )
            canonical_video = (
                str(Path(video_path).resolve(strict=False))
                if video_path and Path(video_path).is_absolute()
                else video_path
            )
            metadata_matches = [
                target
                for target in targets
                if canonical_video == target["video_path"]
                and cell is not None
                and target["cell_label"] == cell.strip().upper()
                and analysis is not None
                and target["analysis_type"] == analysis.strip().lower()
            ]
            if len(metadata_matches) == 1:
                suggested_target_id = metadata_matches[0][
                    "tracking_target_id"
                ]
                review_status = "LINKED_BY_EXACT_METADATA"
                reason = (
                    "exact registered video path, cell, and analysis found "
                    "in session metadata"
                )
            else:
                path_target_ids = [
                    target_id
                    for target_id in target_ids
                    if target_id in str(session_path)
                ]
                suggested_target_id = (
                    path_target_ids[0]
                    if len(path_target_ids) == 1
                    else None
                )
                review_status = "UNRESOLVED"
                reason = (
                    "no exact registered target identity in metadata"
                    if run_metadata or session_json
                    else "trajectory files found without session identity metadata"
                )
                if suggested_target_id is not None:
                    evidence.append(
                        "stable target token found only in session path; "
                        "manual confirmation required"
                    )
        missing_parts: list[str] = []
        if session_json is None:
            missing_parts.append("session.json")
        if not trajectories:
            missing_parts.append("recognized trajectory output")
        if missing_parts:
            review_status = "UNRESOLVED"
            reason = "incomplete session; missing " + " and ".join(
                missing_parts
            )
        evidence.append(reason)
        orphan_id = _stable_id("orphan", str(session_path))
        with connect_database(database_path) as connection:
            connection.execute(
                """
                INSERT INTO orphan_sessions (
                    orphan_session_id, session_path, run_metadata_path,
                    session_json_path, session_link_path,
                    trajectory_paths_json, orphan_reason,
                    suggested_tracking_target_id,
                    evidence_summary_json, review_status,
                    first_seen_at, last_seen_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_path) DO UPDATE SET
                    run_metadata_path = excluded.run_metadata_path,
                    session_json_path = excluded.session_json_path,
                    session_link_path = excluded.session_link_path,
                    trajectory_paths_json = excluded.trajectory_paths_json,
                    orphan_reason = excluded.orphan_reason,
                    suggested_tracking_target_id =
                        excluded.suggested_tracking_target_id,
                    evidence_summary_json = excluded.evidence_summary_json,
                    review_status = excluded.review_status,
                    last_seen_at = excluded.last_seen_at
                """,
                (
                    orphan_id,
                    str(session_path),
                    str(run_metadata) if run_metadata else None,
                    str(session_json) if session_json else None,
                    str(session_link) if session_link else None,
                    json.dumps(
                        [str(path) for path in trajectories], sort_keys=True
                    ),
                    reason,
                    suggested_target_id,
                    json.dumps(evidence, sort_keys=True),
                    review_status,
                    timestamp,
                    timestamp,
                ),
            )


def _refresh_duplicate_candidates(
    database_path: str | Path, *, timestamp: str
) -> None:
    with connect_database(database_path) as connection:
        connection.execute("DELETE FROM legacy_duplicate_candidates")
        for column, evidence_kind in (
            ("stable_source_id", "STABLE_SOURCE_ID"),
            ("supplied_checksum", "SUPPLIED_SHA256"),
        ):
            groups = connection.execute(
                f"""
                SELECT {column} AS evidence_value,
                       GROUP_CONCAT(canonical_path, char(10)) AS paths,
                       COUNT(*) AS candidate_count
                FROM legacy_inventory
                WHERE {column} IS NOT NULL
                GROUP BY {column}
                HAVING COUNT(*) > 1
                """
            ).fetchall()
            for group in groups:
                paths = sorted(group["paths"].splitlines())
                value = group["evidence_value"]
                connection.execute(
                    """
                    INSERT INTO legacy_duplicate_candidates (
                        duplicate_candidate_id, evidence_kind,
                        evidence_value, paths_json, candidate_count,
                        review_status, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, 'NEEDS_HUMAN_REVIEW', ?)
                    """,
                    (
                        _stable_id(
                            "duplicate", f"{evidence_kind}\x1f{value}"
                        ),
                        evidence_kind,
                        value,
                        json.dumps(paths),
                        len(paths),
                        timestamp,
                    ),
                )


def _export_rows(
    path: Path,
    *,
    columns: tuple[str, ...],
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=columns)
            writer.writeheader()
            writer.writerows(
                {column: row.get(column) for column in columns}
                for row in rows
            )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return {
        "path": str(path),
        "sha256": sha256_path(path),
        "row_count": len(rows),
    }


def list_orphan_sessions(
    database_path: str | Path, *, unresolved_only: bool = False
) -> list[dict[str, Any]]:
    if not Path(database_path).is_file():
        return []
    initialize_legacy_schema(database_path)
    query = "SELECT * FROM orphan_sessions"
    if unresolved_only:
        query += " WHERE review_status = 'UNRESOLVED'"
    query += " ORDER BY session_path"
    with connect_database(database_path) as connection:
        return [dict(row) for row in connection.execute(query).fetchall()]


def list_toml_identity_reviews(
    database_path: str | Path,
    *,
    needs_review_only: bool = False,
) -> list[dict[str, Any]]:
    if not Path(database_path).is_file():
        return []
    initialize_legacy_schema(database_path)
    query = "SELECT * FROM toml_identity_reviews"
    if needs_review_only:
        query += (
            " WHERE review_status IN "
            "('NEEDS_HUMAN_IDENTITY_REVIEW', 'DRAFT_TARGET_CREATED')"
        )
    query += " ORDER BY toml_path, toml_hash"
    with connect_database(database_path) as connection:
        return [dict(row) for row in connection.execute(query).fetchall()]


def list_duplicate_candidates(
    database_path: str | Path,
) -> list[dict[str, Any]]:
    if not Path(database_path).is_file():
        return []
    initialize_legacy_schema(database_path)
    with connect_database(database_path) as connection:
        rows = connection.execute(
            """
            SELECT * FROM legacy_duplicate_candidates
            ORDER BY evidence_kind, evidence_value
            """
        ).fetchall()
    return [dict(row) for row in rows]


def export_legacy_review_reports(
    database_path: str | Path,
    export_directory: str | Path,
) -> dict[str, dict[str, Any]]:
    output = Path(export_directory)
    return {
        "orphan_sessions": _export_rows(
            output / "orphan_sessions.csv",
            columns=ORPHAN_EXPORT_COLUMNS,
            rows=list_orphan_sessions(
                database_path, unresolved_only=True
            ),
        ),
        "toml_identity_review_needed": _export_rows(
            output / "toml_identity_review_needed.csv",
            columns=TOML_REVIEW_EXPORT_COLUMNS,
            rows=list_toml_identity_reviews(
                database_path, needs_review_only=True
            ),
        ),
        "duplicates_audit": _export_rows(
            output / "duplicates_audit.csv",
            columns=DUPLICATE_EXPORT_COLUMNS,
            rows=list_duplicate_candidates(database_path),
        ),
    }


def scan_existing_data(
    database_path: str | Path,
    config: FirebirdBackendConfig,
    *,
    authenticated_user: str,
) -> dict[str, Any]:
    """Inventory approved roots without modifying any discovered source."""

    if not authenticated_user.strip():
        raise ValueError("authenticated_user must not be empty")
    initialize_legacy_schema(database_path)
    roots = config.existing_data_roots
    started_at = _utc_now()
    scan_id = _stable_id(
        "legacyscan", f"{started_at}\x1f{authenticated_user}\x1f{uuid.uuid4()}"
    )
    files: list[tuple[str, Path]] = []
    seen_paths: set[str] = set()
    issue_records: list[tuple[Path | None, str, str | None]] = []
    review_issue_count = 0

    for root in roots:
        walk_errors: list[OSError] = []
        for directory_path, directory_names, filenames in os.walk(
            root, followlinks=False, onerror=walk_errors.append
        ):
            directory = Path(directory_path)
            directory_names[:] = [
                name
                for name in directory_names
                if not name.startswith(".")
                and not (directory / name).is_symlink()
                and not (directory / name).resolve(
                    strict=False
                ).is_relative_to(config.registry_root)
            ]
            for filename in filenames:
                candidate = directory / filename
                if filename.startswith(".") or candidate.is_symlink():
                    continue
                if filename.lower().endswith(_PARTIAL_SUFFIXES):
                    issue_records.append(
                        (candidate, "PARTIAL_TRANSFER_NAME", None)
                    )
                    continue
                canonical = candidate.resolve(strict=False)
                if (
                    not _inside_roots(canonical, roots)
                    or canonical.is_relative_to(config.registry_root)
                ):
                    issue_records.append(
                        (canonical, "OUTSIDE_APPROVED_ROOT", None)
                    )
                    continue
                item_kind = _classify(canonical, config)
                if item_kind is None:
                    continue
                if str(canonical) in seen_paths:
                    continue
                seen_paths.add(str(canonical))
                files.append((item_kind, canonical))
        issue_records.extend(
            (Path(error.filename) if error.filename else root,
             "DIRECTORY_SCAN_FAILED", str(error))
            for error in walk_errors
        )

    timestamp = _utc_now()
    reviewable_files: list[tuple[str, Path]] = []
    observed_existing_paths: set[str] = set()
    with connect_database(database_path) as connection:
        for item_kind, path in files:
            try:
                stat = path.stat()
                previous = connection.execute(
                    """
                    SELECT size_bytes, mtime_ns, exists_on_scan,
                           stable_observation_count
                    FROM legacy_inventory WHERE canonical_path = ?
                    """,
                    (str(path),),
                ).fetchone()
                stable_count = (
                    previous["stable_observation_count"] + 1
                    if previous is not None
                    and previous["exists_on_scan"] == 1
                    and previous["size_bytes"] == stat.st_size
                    and previous["mtime_ns"] == stat.st_mtime_ns
                    else 1
                )
                age_seconds = (time.time_ns() - stat.st_mtime_ns) / 1e9
                content_hash = (
                    sha256_path(path)
                    if item_kind
                    in {
                        "toml",
                        "run_metadata",
                        "session_metadata",
                        "session_link",
                        "transfer_manifest",
                        "metadata_sidecar",
                    }
                    and stat.st_size <= _MAX_METADATA_BYTES
                    else None
                )
                _upsert_inventory(
                    connection,
                    path=path,
                    item_kind=item_kind,
                    timestamp=timestamp,
                    exists_on_scan=True,
                    size_bytes=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                    content_hash=content_hash,
                    stable_observation_count=stable_count,
                )
                observed_existing_paths.add(str(path))
                if age_seconds < config.minimum_file_age_seconds:
                    issue_records.append(
                        (
                            path,
                            "TOO_NEW_FOR_LEGACY_REVIEW",
                            f"age_seconds={max(age_seconds, 0):.3f}",
                        )
                    )
                elif stable_count < config.required_stable_scans:
                    issue_records.append(
                        (
                            path,
                            "AWAITING_STABLE_LEGACY_OBSERVATION",
                            (
                                f"observed={stable_count}; "
                                f"required={config.required_stable_scans}"
                            ),
                        )
                    )
                else:
                    reviewable_files.append((item_kind, path))
            except OSError as error:
                issue_records.append((path, "FILE_READ_FAILED", str(error)))

        for manifest_path in (
            path
            for item_kind, path in reviewable_files
            if item_kind == "transfer_manifest"
        ):
            try:
                manifest = _read_json(manifest_path)
            except (OSError, ValueError, json.JSONDecodeError) as error:
                issue_records.append(
                    (manifest_path, "MANIFEST_INVALID", str(error))
                )
                continue
            for entry in _manifest_entries(manifest):
                referenced = _manifest_path(
                    entry, manifest_path=manifest_path, roots=roots
                )
                if referenced is None:
                    issue_records.append(
                        (
                            manifest_path,
                            "MANIFEST_PATH_INVALID",
                            json.dumps(entry, sort_keys=True),
                        )
                    )
                    continue
                stable_source_id = _find_json_value(
                    entry,
                    {
                        "source_id",
                        "stable_source_id",
                        "globus_source_id",
                    },
                )
                checksum = _normalize_checksum(
                    next(
                        (
                            entry.get(key)
                            for key in ("sha256", "checksum", "file_hash")
                            if entry.get(key) is not None
                        ),
                        None,
                    )
                )
                stat = referenced.stat() if referenced.is_file() else None
                _upsert_inventory(
                    connection,
                    path=referenced,
                    item_kind=(
                        _classify(referenced, config)
                        or "manifest_referenced_file"
                    ),
                    timestamp=timestamp,
                    exists_on_scan=stat is not None,
                    size_bytes=stat.st_size if stat else None,
                    mtime_ns=stat.st_mtime_ns if stat else None,
                    supplied_checksum=checksum,
                    stable_source_id=stable_source_id,
                    provenance_path=str(manifest_path),
                )
                if stat is not None:
                    observed_existing_paths.add(str(referenced))

        inventory_rows = connection.execute(
            "SELECT canonical_path FROM legacy_inventory"
        ).fetchall()
        for inventory_row in inventory_rows:
            inventory_path = Path(inventory_row["canonical_path"])
            if (
                _inside_roots(inventory_path, roots)
                and str(inventory_path) not in observed_existing_paths
            ):
                connection.execute(
                    """
                    UPDATE legacy_inventory
                    SET exists_on_scan = 0
                    WHERE canonical_path = ?
                    """,
                    (str(inventory_path),),
                )

        connection.execute(
            """
            INSERT INTO legacy_scan_runs (
                legacy_scan_id, started_at, completed_at,
                authenticated_user, roots_json, files_seen, issue_count
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                scan_id,
                started_at,
                timestamp,
                authenticated_user.strip(),
                json.dumps([str(root) for root in roots]),
                len(files),
                len(issue_records),
            ),
        )
        for path, reason, detail in issue_records:
            _record_issue(
                connection,
                scan_id=scan_id,
                path=path,
                reason=reason,
                detail=detail,
                timestamp=timestamp,
            )

    for item_kind, path in files:
        if (item_kind, path) not in reviewable_files:
            continue
        if item_kind == "toml":
            try:
                _review_toml(
                    database_path,
                    path=path,
                    authenticated_user=authenticated_user,
                    timestamp=timestamp,
                )
            except (OSError, UnicodeError, ValueError) as error:
                review_issue_count += 1
                with connect_database(database_path) as connection:
                    _record_issue(
                        connection,
                        scan_id=scan_id,
                        path=path,
                        reason="TOML_REVIEW_FAILED",
                        detail=str(error),
                        timestamp=timestamp,
                    )
    if review_issue_count:
        with connect_database(database_path) as connection:
            connection.execute(
                """
                UPDATE legacy_scan_runs
                SET issue_count = issue_count + ?
                WHERE legacy_scan_id = ?
                """,
                (review_issue_count, scan_id),
            )
    session_files: dict[Path, list[tuple[str, Path]]] = {}
    linked_session_roots: dict[Path, Path] = {}
    for item_kind, path in reviewable_files:
        if item_kind != "session_link":
            continue
        try:
            raw_link = path.read_text(encoding="utf-8").strip().splitlines()[0]
        except (OSError, UnicodeError, IndexError):
            continue
        linked_root = Path(raw_link).expanduser()
        if not linked_root.is_absolute():
            linked_root = path.parent / linked_root
        linked_root = linked_root.resolve(strict=False)
        if _inside_roots(linked_root, roots):
            linked_session_roots[path.parent] = linked_root
    for item_kind, path in reviewable_files:
        if item_kind in {
            "run_metadata",
            "session_metadata",
            "session_link",
            "trajectory",
        }:
            if item_kind == "session_link":
                session_root = linked_session_roots.get(
                    path.parent, path.parent
                )
            elif item_kind == "run_metadata":
                session_root = linked_session_roots.get(
                    path.parent, path.parent
                )
            else:
                session_root = _session_root(path, item_kind)
            session_files.setdefault(
                session_root, []
            ).append((item_kind, path))
    _review_sessions(database_path, session_files, timestamp=timestamp)
    _refresh_duplicate_candidates(database_path, timestamp=timestamp)
    reports = export_legacy_review_reports(
        database_path, config.exports_directory
    )
    return {
        "legacy_scan_id": scan_id,
        "roots": [str(root) for root in roots],
        "files_seen": len(files),
        "reviewable_files": len(reviewable_files),
        "issue_count": len(issue_records) + review_issue_count,
        "toml_reviews": len(list_toml_identity_reviews(database_path)),
        "orphan_sessions": len(
            list_orphan_sessions(database_path, unresolved_only=True)
        ),
        "duplicate_candidates": len(
            list_duplicate_candidates(database_path)
        ),
        "reports": reports,
    }
