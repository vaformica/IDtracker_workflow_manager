"""GUI-independent workflows for the SSH-only macOS client."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Callable, Protocol

from .remote_backend import BACKEND_NAME, PROTOCOL_VERSION
from .ssh_transport import (
    SSHClientConfig,
    SSHTransport,
    SSHTransportError,
    download_verified_artifact,
    upload_toml_file,
)


VIDEO_TYPES = frozenset({"ba", "fight", "other", "unknown"})
_CACHE_MARKER = ".idtracker-workflow-cache"
LAYOUT_POSITION_LABELS = {
    "ba": tuple(
        f"{row}{column}"
        for row in ("A", "B", "C", "D")
        for column in range(1, 6)
    ),
    "fight": tuple(
        f"{row}{column}"
        for row in ("A", "B", "C")
        for column in range(1, 5)
    ),
}


class RequestTransport(Protocol):
    """Small transport surface used by the client workflow."""

    def request(
        self,
        action: str,
        parameters: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ConnectionProfile:
    """Non-secret SSH settings saved by the first-run screen."""

    host: str
    remote_command: str
    remote_config_path: str
    user: str | None = None

    def to_ssh_config(self) -> SSHClientConfig:
        return SSHClientConfig(
            host=self.host,
            user=self.user or None,
            remote_command=self.remote_command,
            remote_config_path=self.remote_config_path,
        )

    @classmethod
    def from_mapping(cls, value: object) -> "ConnectionProfile":
        if not isinstance(value, dict):
            raise ValueError("connection profile must be a JSON object")
        allowed = {"host", "user", "remote_command", "remote_config_path"}
        unexpected = set(value) - allowed
        if unexpected:
            raise ValueError(
                "unexpected connection profile fields: "
                + ", ".join(sorted(unexpected))
            )
        try:
            profile = cls(
                host=str(value["host"]).strip(),
                user=(
                    str(value["user"]).strip()
                    if value.get("user") is not None
                    else None
                ),
                remote_command=str(value["remote_command"]).strip(),
                remote_config_path=str(value["remote_config_path"]).strip(),
            )
        except KeyError as error:
            raise ValueError(
                f"missing connection profile field: {error.args[0]}"
            ) from error
        profile.to_ssh_config()
        return profile


class ConnectionProfileStore:
    """Atomic storage for non-secret first-run connection settings."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()

    def load(self) -> ConnectionProfile | None:
        if not self.path.is_file():
            return None
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ValueError(
                f"connection profile is not valid JSON: {self.path}"
            ) from error
        return ConnectionProfile.from_mapping(value)

    def save(self, profile: ConnectionProfile) -> None:
        profile.to_ssh_config()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.",
            dir=self.path.parent,
            text=True,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(asdict(profile), output, indent=2, sort_keys=True)
                output.write("\n")
            os.chmod(temporary_path, 0o600)
            temporary_path.replace(self.path)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()


class DisposableStillCache:
    """App-owned cache that cannot delete authoritative Firebird artifacts."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory).expanduser().resolve(strict=False)

    @property
    def marker_path(self) -> Path:
        return self.directory / _CACHE_MARKER

    def initialize(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.marker_path.is_file():
            return
        if any(self.directory.iterdir()):
            raise ValueError(
                "refusing to initialize a non-empty unmarked cache directory"
            )
        self.marker_path.write_text(
            "Disposable IDtracker still cache. Safe to clear.\n",
            encoding="utf-8",
        )

    def clear(self) -> int:
        if not self.directory.exists():
            self.initialize()
            return 0
        if not self.directory.is_dir() or not self.marker_path.is_file():
            raise ValueError(
                "refusing to clear a directory not initialized as the "
                "IDtracker still cache"
            )
        removed = 0
        for child in self.directory.iterdir():
            if child == self.marker_path:
                continue
            if child.is_symlink() or child.is_file():
                child.unlink()
                removed += 1
            else:
                raise ValueError(
                    f"refusing to remove unexpected cache directory: {child}"
                )
        return removed

    def remove_cached_artifact(
        self, remote_path: str, expected_sha256: str
    ) -> None:
        self.initialize()
        candidate = self.directory / (
            f"{expected_sha256.lower()}__{Path(remote_path).name}"
        )
        if candidate.parent != self.directory:
            raise ValueError("unsafe cache artifact path")
        if candidate.is_symlink() or candidate.is_file():
            candidate.unlink()


@dataclass(frozen=True)
class VideoRegistration:
    """One explicit remote video/type assignment."""

    video_path: str
    video_type: str

    def __post_init__(self) -> None:
        if not self.video_path.startswith("/"):
            raise ValueError("video_path must be an absolute Firebird path")
        if self.video_type not in VIDEO_TYPES:
            raise ValueError(
                "video_type must be ba, fight, other, or unknown"
            )


class BatchRegistrationError(RuntimeError):
    """A batch stopped after a remote error, retaining confirmed results."""

    def __init__(
        self,
        message: str,
        *,
        completed: list[dict[str, Any]],
        failed: VideoRegistration,
    ) -> None:
        super().__init__(message)
        self.completed = completed
        self.failed = failed


@dataclass(frozen=True)
class StillPreview:
    """A verified local preview tied to authoritative Firebird identity."""

    video_id: str
    video_path: str
    remote_still_path: str
    still_sha256: str
    frame_number: int
    local_cache_path: Path

    def verify_local_cache(self) -> None:
        if not self.local_cache_path.is_file():
            raise ValueError(
                "the verified cached still is missing; download it again"
            )
        digest = hashlib.sha256()
        with self.local_cache_path.open("rb") as input_file:
            for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != self.still_sha256:
            raise ValueError(
                "the cached still no longer matches its verified SHA-256; "
                "download it again"
            )


class RemoteIntakeService:
    """Stage 4 remote intake workflow with no direct Firebird file access."""

    def __init__(
        self,
        transport: RequestTransport,
        *,
        ssh_config: SSHClientConfig,
        cache: DisposableStillCache,
        downloader: Callable[..., Path] = download_verified_artifact,
        uploader: Callable[..., str] = upload_toml_file,
    ) -> None:
        self.transport = transport
        self.ssh_config = ssh_config
        self.cache = cache
        self.downloader = downloader
        self.uploader = uploader

    @classmethod
    def from_profile(
        cls,
        profile: ConnectionProfile,
        *,
        cache_directory: str | Path,
    ) -> "RemoteIntakeService":
        ssh_config = profile.to_ssh_config()
        return cls(
            SSHTransport(ssh_config),
            ssh_config=ssh_config,
            cache=DisposableStillCache(cache_directory),
        )

    def check_connection(self) -> dict[str, Any]:
        health = self.transport.request("health")
        if health.get("backend") != BACKEND_NAME:
            raise SSHTransportError("unexpected Firebird backend identity")
        if health.get("protocol_version") != PROTOCOL_VERSION:
            raise SSHTransportError("Firebird protocol version mismatch")
        if not isinstance(health.get("authenticated_user"), str):
            raise SSHTransportError(
                "Firebird did not report an authenticated user"
            )
        if not isinstance(health.get("video_roots"), list):
            raise SSHTransportError("Firebird did not report video roots")
        return health

    def browse(self, remote_path: str | None = None) -> dict[str, Any]:
        parameters = {} if remote_path is None else {"remote_path": remote_path}
        return self.transport.request("list_directory", parameters)

    def browse_search_folder(self, remote_path: str | None = None) -> dict[str, Any]:
        parameters = {} if remote_path is None else {"remote_path": remote_path}
        return self.transport.request("list_search_directory", parameters)

    def browse_session(self, remote_path: str | None = None) -> dict[str, Any]:
        parameters = {} if remote_path is None else {"remote_path": remote_path}
        result = self.transport.request("list_session_browser", parameters)
        if not isinstance(result.get("directories"), list) or not isinstance(result.get("videos"), list):
            raise SSHTransportError("invalid Finder-style browser response")
        return result

    def pipeline_queue(self) -> list[dict[str, Any]]:
        items = self.transport.request("pipeline_queue").get("items")
        if not isinstance(items, list):
            raise SSHTransportError("invalid pipeline queue response")
        return items

    def review_video_setup(self, video_path: str) -> dict[str, Any]:
        result = self.transport.request("review_video_setup", {"video_path": video_path})
        if not isinstance(result.get("cells"), list) or not isinstance(result.get("tomls"), list):
            raise SSHTransportError("invalid setup-review response")
        return result

    def prepare_review_still(self, video_path: str) -> StillPreview:
        result = self.transport.request("generate_review_still", {"video_path": video_path})
        required = {
            "video_id": str, "video_path": str, "still_png_path": str,
            "still_hash": str, "still_frame_number": int,
        }
        for field, expected_type in required.items():
            if not isinstance(result.get(field), expected_type):
                raise SSHTransportError(f"Firebird review-still response has invalid {field}")
        self.cache.initialize()
        local_path = self.downloader(
            self.ssh_config, remote_path=result["still_png_path"],
            expected_sha256=result["still_hash"], cache_directory=self.cache.directory,
        )
        return StillPreview(
            video_id=result["video_id"], video_path=result["video_path"],
            remote_still_path=result["still_png_path"], still_sha256=result["still_hash"],
            frame_number=result["still_frame_number"], local_cache_path=local_path,
        )

    def approve_video_setup(
        self, *, video_path: str, video_type: str, cell_labels: list[str],
        toml_attachments: list[dict[str, str]],
    ) -> dict[str, Any]:
        result = self.transport.request(
            "approve_video_setup",
            {
                "video_path": video_path, "video_type": video_type,
                "cell_labels": cell_labels, "toml_attachments": toml_attachments,
            },
        )
        if not isinstance(result.get("workflow_status"), str):
            raise SSHTransportError("invalid setup-approval response")
        return result

    def find_session_workspace(
        self,
        *,
        date: str = "",
        act: str = "",
        video_type: str = "",
        text: str = "",
        search_root: str = "",
    ) -> dict[str, list[dict[str, Any]]]:
        """Find read-only session candidates and their registered context."""

        result = self.transport.request(
            "find_session_workspace",
            {
                "date": date,
                "act": act,
                "video_type": video_type,
                "text": text,
                "search_root": search_root,
            },
        )
        for field in ("candidates", "targets", "toml_versions", "unattached_tomls"):
            if not isinstance(result.get(field), list):
                raise SSHTransportError(f"invalid session-workspace {field}")
        return result

    def list_discovery_queues(self) -> dict[str, list[dict[str, Any]]]:
        videos = self.transport.request(
            "list_discoveries", {"file_kind": "video"}
        ).get("discoveries")
        tomls = self.transport.request(
            "list_discoveries", {"file_kind": "toml"}
        ).get("discoveries")
        if not isinstance(videos, list) or not isinstance(tomls, list):
            raise SSHTransportError("invalid discovery queue response")
        return {"videos": videos, "tomls": tomls}

    def scan_and_list(self) -> dict[str, Any]:
        scan = self.transport.request("scan_files")
        queues = self.list_discovery_queues()
        return {"scan": scan, **queues}

    def register_videos(
        self, registrations: list[VideoRegistration]
    ) -> list[dict[str, Any]]:
        if not registrations:
            raise ValueError("select at least one video to register")
        paths = [item.video_path for item in registrations]
        if len(paths) != len(set(paths)):
            raise ValueError("the registration batch contains duplicate paths")
        completed: list[dict[str, Any]] = []
        for registration in registrations:
            try:
                result = self.transport.request(
                    "register_video",
                    {
                        "video_path": registration.video_path,
                        "video_type": registration.video_type,
                    },
                )
            except SSHTransportError as error:
                raise BatchRegistrationError(
                    str(error),
                    completed=completed,
                    failed=registration,
                ) from error
            completed.append(result)
        return completed

    def prepare_still(
        self, video_id: str, *, force_refresh: bool = False
    ) -> StillPreview:
        result = self.transport.request("get_still_status", {"video_id": video_id})
        if force_refresh or result.get("still_generation_status") != "SUCCESS":
            result = self.transport.request(
                "generate_still", {"video_id": video_id}
            )
        required = {
            "video_id": str,
            "video_path": str,
            "still_png_path": str,
            "still_hash": str,
            "still_frame_number": int,
        }
        for field, expected_type in required.items():
            if not isinstance(result.get(field), expected_type):
                raise SSHTransportError(
                    f"Firebird still response has invalid {field}"
                )
        if result.get("still_generation_status") != "SUCCESS":
            raise SSHTransportError("Firebird did not generate a usable still")
        self.cache.initialize()
        if force_refresh:
            self.cache.remove_cached_artifact(
                result["still_png_path"], result["still_hash"]
            )
        local_path = self.downloader(
            self.ssh_config,
            remote_path=result["still_png_path"],
            expected_sha256=result["still_hash"],
            cache_directory=self.cache.directory,
        )
        return StillPreview(
            video_id=result["video_id"],
            video_path=result["video_path"],
            remote_still_path=result["still_png_path"],
            still_sha256=result["still_hash"],
            frame_number=result["still_frame_number"],
            local_cache_path=local_path,
        )

    def list_targets(
        self, video_id: str, *, include_voided: bool = False
    ) -> list[dict[str, Any]]:
        if not video_id.strip():
            raise ValueError("video_id must not be empty")
        targets = self.transport.request(
            "list_tracking_targets",
            {"video_id": video_id, "include_voided": include_voided},
        ).get("targets")
        if not isinstance(targets, list):
            raise SSHTransportError("invalid tracking-target response")
        return targets

    def void_targets(
        self, tracking_target_ids: list[str], *, reason: str
    ) -> dict[str, Any]:
        return self.transport.request(
            "void_tracking_targets",
            {"tracking_target_ids": tracking_target_ids, "reason": reason},
        )

    def restore_targets(
        self, tracking_target_ids: list[str], *, reason: str
    ) -> dict[str, Any]:
        return self.transport.request(
            "restore_tracking_targets",
            {"tracking_target_ids": tracking_target_ids, "reason": reason},
        )

    def unregister_video(self, video_id: str, *, reason: str) -> dict[str, Any]:
        return self.transport.request(
            "unregister_video", {"video_id": video_id, "reason": reason}
        )

    def create_targets(
        self,
        *,
        video_id: str,
        cell_labels: list[str],
        analysis_type: str,
    ) -> dict[str, Any]:
        normalized_labels = [
            label.strip().upper() for label in cell_labels if label.strip()
        ]
        if not normalized_labels:
            raise ValueError("select and label at least one occupied cell")
        if len(normalized_labels) != len(set(normalized_labels)):
            raise ValueError("occupied cell labels contain duplicates")
        if analysis_type not in VIDEO_TYPES:
            raise ValueError(
                "analysis_type must be ba, fight, other, or unknown"
            )
        result = self.transport.request(
            "create_tracking_targets",
            {
                "video_id": video_id,
                "cell_labels": normalized_labels,
                "analysis_type": analysis_type,
            },
        )
        for key in ("created", "existing"):
            if not isinstance(result.get(key), list):
                raise SSHTransportError(
                    f"invalid create-target response field: {key}"
                )
        if not isinstance(result.get("export_path"), str):
            raise SSHTransportError(
                "create-target response omitted Firebird export path"
            )
        return result

    def export_targets(self) -> dict[str, Any]:
        return self.transport.request("export_tracking_targets")

    def list_all_targets(self) -> list[dict[str, Any]]:
        targets = self.transport.request("list_tracking_targets").get(
            "targets"
        )
        if not isinstance(targets, list):
            raise SSHTransportError("invalid tracking-target response")
        return targets

    def inspect_remote_toml(self, toml_path: str) -> dict[str, Any]:
        result = self.transport.request(
            "inspect_toml", {"toml_path": toml_path}
        )
        if not isinstance(result.get("toml_hash"), str) or not isinstance(
            result.get("suggestions"), list
        ):
            raise SSHTransportError("invalid TOML inspection response")
        return result

    def upload_local_toml(self, local_path: str | Path) -> dict[str, Any]:
        source_input = Path(local_path).expanduser()
        if source_input.is_symlink():
            raise ValueError("select one regular .toml file, not a symlink")
        source = source_input.resolve(strict=True)
        if source.suffix.lower() != ".toml" or not source.is_file():
            raise ValueError("select one regular .toml file")
        local_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        prepared = self.transport.request(
            "prepare_toml_upload", {"filename": source.name}
        )
        remote_path = prepared.get("remote_upload_path")
        if not isinstance(remote_path, str):
            raise SSHTransportError("invalid TOML upload preparation response")
        self.uploader(
            self.ssh_config,
            local_path=source,
            remote_path=remote_path,
        )
        inspected = self.inspect_remote_toml(remote_path)
        if inspected["toml_hash"] != local_hash:
            raise SSHTransportError(
                "uploaded TOML hash does not match the local source"
            )
        return inspected

    def attach_toml(
        self, *, toml_path: str, tracking_target_id: str
    ) -> dict[str, Any]:
        result = self.transport.request(
            "attach_toml",
            {
                "toml_path": toml_path,
                "tracking_target_id": tracking_target_id,
            },
        )
        if result.get("status") not in {"IMPORTED", "ALREADY_IMPORTED"}:
            raise SSHTransportError("invalid TOML attachment response")
        if not isinstance(result.get("toml_version"), dict):
            raise SSHTransportError("TOML attachment omitted version metadata")
        return result

    def list_toml_versions(
        self, tracking_target_id: str | None = None
    ) -> list[dict[str, Any]]:
        parameters = (
            {}
            if tracking_target_id is None
            else {"tracking_target_id": tracking_target_id}
        )
        versions = self.transport.request(
            "list_toml_versions", parameters
        ).get("toml_versions")
        if not isinstance(versions, list):
            raise SSHTransportError("invalid TOML-version response")
        return versions

    def scan_existing_data(self) -> dict[str, Any]:
        result = self.transport.request("scan_existing_data")
        for field in (
            "files_seen",
            "issue_count",
            "toml_reviews",
            "orphan_sessions",
            "duplicate_candidates",
        ):
            if not isinstance(result.get(field), int):
                raise SSHTransportError(
                    f"invalid existing-data scan field: {field}"
                )
        if not isinstance(result.get("reports"), dict):
            raise SSHTransportError(
                "existing-data scan omitted review reports"
            )
        return result

    def list_legacy_reviews(self) -> dict[str, list[dict[str, Any]]]:
        result = self.transport.request("list_legacy_reviews")
        expected = (
            "orphan_sessions",
            "toml_identity_reviews",
            "duplicate_candidates",
        )
        for field in expected:
            if not isinstance(result.get(field), list):
                raise SSHTransportError(
                    f"invalid existing-data review field: {field}"
                )
        return {field: result[field] for field in expected}

    def export_legacy_review_reports(self) -> dict[str, Any]:
        result = self.transport.request("export_legacy_review_reports")
        if not isinstance(result.get("reports"), dict):
            raise SSHTransportError("invalid legacy report export response")
        return result


def layout_position_count(layout: str) -> int:
    """Return the number of authoritative visible positions for a layout."""

    normalized = layout.strip().lower()
    if normalized in LAYOUT_POSITION_LABELS:
        return len(LAYOUT_POSITION_LABELS[normalized])
    if normalized in {"other", "unknown"}:
        return 0
    raise ValueError("layout must be ba, fight, other, or unknown")


def layout_position_labels(layout: str) -> tuple[str, ...]:
    """Return the lab-defined labels displayed for a known position layout."""

    normalized = layout.strip().lower()
    if normalized in LAYOUT_POSITION_LABELS:
        return LAYOUT_POSITION_LABELS[normalized]
    if normalized in {"other", "unknown"}:
        return ()
    raise ValueError("layout must be ba, fight, other, or unknown")


def filename_for_display(path: str) -> str:
    """Return a compact filename while retaining canonical paths in state."""

    return Path(path).name or path


def table_row_matches_query(values: tuple[object, ...], query: str) -> bool:
    """Match a case-insensitive table search against any displayed value."""

    normalized = query.strip().casefold()
    return not normalized or any(
        normalized in str(value).casefold() for value in values
    )


def selected_position_labels(
    selections: list[tuple[bool, str]],
) -> list[str]:
    """Validate explicit labels for checked visual positions."""

    labels: list[str] = []
    for position, (selected, label) in enumerate(selections, start=1):
        if not selected:
            continue
        normalized = label.strip().upper()
        if not normalized:
            raise ValueError(
                f"occupied position {position} requires an explicit cell label"
            )
        labels.append(normalized)
    if len(labels) != len(set(labels)):
        raise ValueError("occupied cell labels contain duplicates")
    return labels


def find_local_tomls(directory: str | Path) -> list[Path]:
    """Find regular visible TOMLs without following directory symlinks."""

    root = Path(directory).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("TOML folder must be a directory")
    results: list[Path] = []
    for directory_path, directory_names, filenames in os.walk(
        root, followlinks=False
    ):
        directory_names[:] = [
            name
            for name in directory_names
            if not name.startswith(".")
            and not (Path(directory_path) / name).is_symlink()
        ]
        for filename in filenames:
            candidate = Path(directory_path) / filename
            if (
                not filename.startswith(".")
                and candidate.suffix.lower() == ".toml"
                and candidate.is_file()
                and not candidate.is_symlink()
            ):
                results.append(candidate.resolve(strict=True))
    return sorted(results)


def default_profile_path() -> Path:
    return (
        Path.home()
        / "Library"
        / "Application Support"
        / "IDtracker Workflow Manager"
        / "connection.json"
    )


def default_cache_directory() -> Path:
    return (
        Path.home()
        / "Library"
        / "Caches"
        / "IDtracker Workflow Manager"
        / "stills"
    )
