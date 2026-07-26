"""Conservative TOML matching, versioning, registry copies, and sidecars."""

from __future__ import annotations

import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from typing import Any
import uuid

from .registry import connect_database


_TOML_NAMESPACE = uuid.UUID("3e792987-975a-4f86-ab8a-e6bd1d11c991")
_VIDEO_EXTENSIONS = (".avi", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg")
_QUOTED_VALUE = re.compile(r"""(?P<value>"(?:[^"\\]|\\.)*"|'[^']*')""")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS toml_versions (
    toml_version_id TEXT PRIMARY KEY,
    tracking_target_id TEXT NOT NULL,
    toml_registry_path TEXT NOT NULL UNIQUE,
    original_toml_path TEXT NOT NULL,
    sidecar_metadata_path TEXT NOT NULL UNIQUE,
    toml_hash TEXT NOT NULL,
    toml_version_number INTEGER NOT NULL,
    is_current INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    import_method TEXT NOT NULL,
    match_confidence TEXT NOT NULL,
    match_evidence TEXT NOT NULL,
    settings_summary_json TEXT,
    notes TEXT,
    toml_creation_method TEXT NOT NULL DEFAULT 'manual_import_existing',
    toml_template_id TEXT,
    toml_generated_by_script_version TEXT,
    toml_manual_review_status TEXT NOT NULL DEFAULT 'MANUALLY_ATTACHED',
    toml_manual_reviewed_by TEXT,
    toml_manual_reviewed_at TEXT,
    FOREIGN KEY (tracking_target_id)
        REFERENCES tracking_targets(tracking_target_id),
    UNIQUE (tracking_target_id, toml_version_number),
    UNIQUE (tracking_target_id, toml_hash)
);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def initialize_toml_schema(database_path: str | Path) -> None:
    with connect_database(database_path) as connection:
        connection.executescript(_SCHEMA)


def sha256_path(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as input_file:
        for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _toml_strings(path: Path) -> list[str]:
    """Extract actual quoted TOML values without treating comments as data."""

    values: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line_parts: list[str] = []
        quote: str | None = None
        escaped = False
        for character in raw_line:
            if escaped:
                line_parts.append(character)
                escaped = False
                continue
            if character == "\\" and quote == '"':
                line_parts.append(character)
                escaped = True
                continue
            if character in {'"', "'"}:
                if quote == character:
                    quote = None
                elif quote is None:
                    quote = character
                line_parts.append(character)
                continue
            if character == "#" and quote is None:
                break
            line_parts.append(character)
        line = "".join(line_parts)
        if "=" not in line:
            continue
        value_text = line.split("=", 1)[1]
        for match in _QUOTED_VALUE.finditer(value_text):
            token = match.group("value")
            try:
                value = ast.literal_eval(token)
            except (SyntaxError, ValueError):
                continue
            if isinstance(value, str) and value:
                values.append(value)
    return values


def _sidecar_target_id(path: Path) -> str | None:
    candidates = (
        path.with_suffix(".metadata.json"),
        Path(f"{path}.metadata.json"),
    )
    for candidate in candidates:
        if not candidate.is_file() or candidate.is_symlink():
            continue
        try:
            value = json.loads(candidate.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(value, dict) and isinstance(
            value.get("tracking_target_id"), str
        ):
            return value["tracking_target_id"].strip()
    return None


def _token_in_filename(filename: str, token: str) -> bool:
    pattern = rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])"
    return re.search(pattern, filename, flags=re.IGNORECASE) is not None


def suggest_target_matches(
    database_path: str | Path,
    toml_path: str | Path,
) -> list[dict[str, Any]]:
    """Return ranked evidence without making an attachment decision."""

    path_input = Path(toml_path)
    if path_input.is_symlink():
        raise ValueError("TOML source must not be a symlink")
    path = path_input.resolve(strict=True)
    if path.suffix.lower() != ".toml" or not path.is_file():
        raise ValueError("TOML source must be a regular .toml file")
    strings = _toml_strings(path)
    string_set = set(strings)
    video_paths = {
        value for value in strings if value.lower().endswith(_VIDEO_EXTENSIONS)
    }
    canonical_video_paths = {
        str(Path(value).expanduser().resolve(strict=False))
        for value in video_paths
        if Path(value).expanduser().is_absolute()
    }
    video_filenames = {Path(value).name for value in video_paths}
    sidecar_target = _sidecar_target_id(path)

    with connect_database(database_path) as connection:
        targets = connection.execute(
            """
            SELECT tracking_target_id, video_id, video_path, video_filename,
                   cell_label, analysis_type, target_status
            FROM tracking_targets
            ORDER BY video_path, cell_label, analysis_type
            """
        ).fetchall()

    ranked: dict[str, dict[str, Any]] = {}

    def add(row: sqlite3.Row, rank: int, confidence: str, evidence: str) -> None:
        target_id = row["tracking_target_id"]
        current = ranked.get(target_id)
        if current is not None and current["rank"] <= rank:
            return
        ranked[target_id] = {
            **dict(row),
            "rank": rank,
            "match_confidence": confidence,
            "match_evidence": evidence,
        }

    for row in targets:
        if sidecar_target and sidecar_target == row["tracking_target_id"]:
            add(
                row,
                1,
                "EXACT_SIDECAR",
                "adjacent sidecar tracking_target_id matched exactly",
            )
        if row["video_path"] in string_set or str(
            Path(row["video_path"]).resolve(strict=False)
        ) in canonical_video_paths:
            add(
                row,
                2,
                "EXACT_VIDEO_PATH",
                "exact registered video path found inside TOML",
            )
        if row["video_filename"] in video_filenames or row[
            "video_filename"
        ] in string_set:
            add(
                row,
                3,
                "EXACT_VIDEO_FILENAME",
                "exact registered video filename found inside TOML",
            )
        if row["tracking_target_id"] in path.name:
            add(
                row,
                4,
                "TARGET_TOKEN_FILENAME",
                "full stable tracking_target_id found in TOML filename",
            )
        if _token_in_filename(path.stem, row["cell_label"]):
            add(
                row,
                5,
                "CELL_LABEL_FILENAME_ONLY",
                "cell label token found in filename; manual confirmation required",
            )
    return sorted(
        ranked.values(),
        key=lambda item: (
            item["rank"],
            item["video_path"],
            item["cell_label"],
            item["analysis_type"],
        ),
    )


def list_toml_versions(
    database_path: str | Path,
    *,
    tracking_target_id: str | None = None,
) -> list[dict[str, Any]]:
    initialize_toml_schema(database_path)
    query = "SELECT * FROM toml_versions"
    parameters: tuple[str, ...] = ()
    if tracking_target_id is not None:
        query += " WHERE tracking_target_id = ?"
        parameters = (tracking_target_id,)
    query += " ORDER BY tracking_target_id, toml_version_number"
    with connect_database(database_path) as connection:
        rows = connection.execute(query, parameters).fetchall()
    return [dict(row) for row in rows]


def import_toml_version(
    database_path: str | Path,
    *,
    source_path: str | Path,
    registry_directory: str | Path,
    tracking_target_id: str,
    created_by: str,
    import_method: str,
    match_confidence: str,
    match_evidence: str,
) -> dict[str, Any]:
    """Preserve a source and create one duplicate-safe target TOML version."""

    source_input = Path(source_path)
    if source_input.is_symlink():
        raise ValueError("TOML source must not be a symlink")
    source = source_input.resolve(strict=True)
    if source.suffix.lower() != ".toml" or not source.is_file():
        raise ValueError("TOML source must be a regular .toml file")
    if not created_by.strip():
        raise ValueError("created_by must not be empty")
    source_hash = sha256_path(source)
    imported_at = _utc_now()
    source_created_at = datetime.fromtimestamp(
        source.stat().st_mtime, timezone.utc
    ).isoformat(timespec="seconds")
    initialize_toml_schema(database_path)

    with connect_database(database_path) as connection:
        target = connection.execute(
            "SELECT * FROM tracking_targets WHERE tracking_target_id = ?",
            (tracking_target_id,),
        ).fetchone()
        if target is None:
            raise ValueError(
                f"unknown tracking_target_id: {tracking_target_id}"
            )
        duplicate = connection.execute(
            """
            SELECT * FROM toml_versions
            WHERE tracking_target_id = ? AND toml_hash = ?
            """,
            (tracking_target_id, source_hash),
        ).fetchone()
        if duplicate is not None:
            return {"status": "ALREADY_IMPORTED", "toml_version": dict(duplicate)}
        version_number = connection.execute(
            """
            SELECT COALESCE(MAX(toml_version_number), 0) + 1
            FROM toml_versions WHERE tracking_target_id = ?
            """,
            (tracking_target_id,),
        ).fetchone()[0]

    version_identity = (
        f"{tracking_target_id}\x1f{version_number}\x1f{source_hash}"
    )
    version_id = f"toml_{uuid.uuid5(_TOML_NAMESPACE, version_identity).hex}"
    target_directory = Path(registry_directory) / tracking_target_id
    target_directory.mkdir(parents=True, exist_ok=True)
    base_name = f"{tracking_target_id}__toml_v{version_number:03d}"
    registry_path = target_directory / f"{base_name}.toml"
    sidecar_path = target_directory / f"{base_name}.metadata.json"
    if registry_path.exists() or sidecar_path.exists():
        raise ValueError(
            "registry destination already exists without a matching database row"
        )

    temporary_toml = target_directory / f".{base_name}.{uuid.uuid4().hex}.tmp"
    temporary_sidecar = target_directory / (
        f".{base_name}.{uuid.uuid4().hex}.metadata.tmp"
    )
    sidecar = {
        "toml_version_id": version_id,
        "tracking_target_id": tracking_target_id,
        "video_id": target["video_id"],
        "video_filename": target["video_filename"],
        "video_path": target["video_path"],
        "cell_label": target["cell_label"],
        "analysis_type": target["analysis_type"],
        "toml_version": version_number,
        "toml_hash": source_hash,
        "created_at": source_created_at,
        "created_by": created_by.strip(),
        "imported_at": imported_at,
        "original_toml_path": str(source),
        "import_method": import_method,
        "match_confidence": match_confidence,
        "match_evidence": match_evidence,
    }
    try:
        shutil.copyfile(source, temporary_toml, follow_symlinks=False)
        if sha256_path(temporary_toml) != source_hash:
            raise ValueError("registry TOML copy hash mismatch")
        temporary_sidecar.write_text(
            json.dumps(sidecar, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary_toml, registry_path)
        os.replace(temporary_sidecar, sidecar_path)
        try:
            with connect_database(database_path) as connection:
                connection.execute(
                    """
                    UPDATE toml_versions SET is_current = 0
                    WHERE tracking_target_id = ?
                    """,
                    (tracking_target_id,),
                )
                connection.execute(
                    """
                    INSERT INTO toml_versions (
                        toml_version_id, tracking_target_id,
                        toml_registry_path, original_toml_path,
                        sidecar_metadata_path, toml_hash,
                        toml_version_number, is_current, created_at,
                        created_by, imported_at, import_method,
                        match_confidence, match_evidence,
                        toml_creation_method, toml_manual_review_status,
                        toml_manual_reviewed_by, toml_manual_reviewed_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?,
                            'manual_import_existing', 'MANUALLY_ATTACHED',
                            ?, ?)
                    """,
                    (
                        version_id,
                        tracking_target_id,
                        str(registry_path),
                        str(source),
                        str(sidecar_path),
                        source_hash,
                        version_number,
                        source_created_at,
                        created_by.strip(),
                        imported_at,
                        import_method,
                        match_confidence,
                        match_evidence,
                        created_by.strip(),
                        imported_at,
                    ),
                )
                connection.execute(
                    """
                    UPDATE tracking_targets
                    SET current_toml_version_id = ?, updated_at = ?
                    WHERE tracking_target_id = ?
                    """,
                    (version_id, imported_at, tracking_target_id),
                )
        except Exception:
            registry_path.unlink(missing_ok=True)
            sidecar_path.unlink(missing_ok=True)
            raise
    finally:
        temporary_toml.unlink(missing_ok=True)
        temporary_sidecar.unlink(missing_ok=True)
    rows = list_toml_versions(
        database_path, tracking_target_id=tracking_target_id
    )
    imported = next(row for row in rows if row["toml_version_id"] == version_id)
    return {"status": "IMPORTED", "toml_version": imported}
