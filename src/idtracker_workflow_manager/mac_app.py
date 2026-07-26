"""Tkinter macOS client for remote Firebird video intake and still review."""

from __future__ import annotations

import argparse
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

from .mac_client import (
    BatchRegistrationError,
    ConnectionProfile,
    ConnectionProfileStore,
    RemoteIntakeService,
    VideoRegistration,
    default_cache_directory,
    default_profile_path,
)


class RemoteIntakeApp:
    """Stage 4 interface; all authoritative work goes through SSH."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        profile_store: ConnectionProfileStore,
        cache_directory: Path,
    ) -> None:
        self.root = root
        self.profile_store = profile_store
        self.cache_directory = cache_directory
        self.service: RemoteIntakeService | None = None
        self.browser_rows: dict[str, dict[str, Any]] = {}
        self.intake_rows: dict[str, dict[str, Any]] = {}
        self.preview_image: tk.PhotoImage | None = None
        self.current_preview_video_id: str | None = None

        root.title("IDtracker Workflow Manager")
        root.geometry("1180x820")
        self.status = tk.StringVar(value="Configure the Firebird connection.")
        self._build_connection_panel()
        self._build_notebook()
        ttk.Label(root, textvariable=self.status, anchor="w").pack(
            fill="x", padx=10, pady=(0, 8)
        )
        self._load_profile()

    def _build_connection_panel(self) -> None:
        panel = ttk.LabelFrame(self.root, text="Firebird SSH connection")
        panel.pack(fill="x", padx=10, pady=8)
        self.host = tk.StringVar(value="firebird")
        self.user = tk.StringVar()
        self.remote_command = tk.StringVar(
            value="/absolute/path/idtracker-firebird-backend"
        )
        self.remote_config = tk.StringVar(
            value="/absolute/path/backend.json"
        )
        fields = (
            ("Host / SSH alias", self.host, 16),
            ("User", self.user, 14),
            ("Backend command", self.remote_command, 36),
            ("Backend config", self.remote_config, 36),
        )
        for column, (label, variable, width) in enumerate(fields):
            ttk.Label(panel, text=label).grid(
                row=0, column=column, padx=4, sticky="w"
            )
            ttk.Entry(panel, textvariable=variable, width=width).grid(
                row=1, column=column, padx=4, pady=(0, 6), sticky="ew"
            )
            panel.columnconfigure(column, weight=1)
        ttk.Button(
            panel, text="Test and save", command=self._connect
        ).grid(row=1, column=len(fields), padx=6)

    def _build_notebook(self) -> None:
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.browser_tab = ttk.Frame(self.notebook)
        self.discovery_tab = ttk.Frame(self.notebook)
        self.intake_tab = ttk.Frame(self.notebook)
        self.preview_tab = ttk.Frame(self.notebook)
        self.notebook.add(self.browser_tab, text="Browse Firebird")
        self.notebook.add(self.discovery_tab, text="New files")
        self.notebook.add(self.intake_tab, text="Register videos")
        self.notebook.add(self.preview_tab, text="Still preview")
        self._build_browser()
        self._build_discovery()
        self._build_intake()
        self._build_preview()

    def _tree(
        self,
        parent: ttk.Frame,
        columns: tuple[str, ...],
        *,
        selectmode: str = "extended",
    ) -> ttk.Treeview:
        tree = ttk.Treeview(
            parent,
            columns=columns,
            show="headings",
            selectmode=selectmode,
        )
        for column in columns:
            tree.heading(column, text=column.replace("_", " ").title())
            tree.column(column, width=180, stretch=True)
        tree.pack(fill="both", expand=True, padx=6, pady=6)
        return tree

    def _build_browser(self) -> None:
        controls = ttk.Frame(self.browser_tab)
        controls.pack(fill="x")
        ttk.Button(
            controls, text="Show approved roots", command=lambda: self._browse(None)
        ).pack(side="left", padx=6, pady=6)
        ttk.Button(
            controls, text="Open selected", command=self._open_selected
        ).pack(side="left", padx=6)
        ttk.Button(
            controls, text="Add selected videos", command=self._add_selected
        ).pack(side="left", padx=6)
        self.browser_path = tk.StringVar(value="Server-approved roots")
        ttk.Label(controls, textvariable=self.browser_path).pack(
            side="left", padx=12
        )
        self.browser_tree = self._tree(
            self.browser_tab, ("name", "kind", "firebird_path")
        )
        self.browser_tree.bind("<Double-1>", lambda _: self._open_selected())

    def _build_discovery(self) -> None:
        controls = ttk.Frame(self.discovery_tab)
        controls.pack(fill="x")
        ttk.Button(
            controls, text="Scan for new files", command=self._scan
        ).pack(side="left", padx=6, pady=6)
        ttk.Button(
            controls, text="Refresh queues", command=self._refresh_queues
        ).pack(side="left", padx=6)
        ttk.Label(
            self.discovery_tab,
            text="Unregistered videos (no automatic registration)",
        ).pack(anchor="w", padx=6)
        self.video_discovery_tree = self._tree(
            self.discovery_tab, ("status", "firebird_path")
        )
        ttk.Button(
            self.discovery_tab,
            text="Add selected videos to registration",
            command=self._add_discovered,
        ).pack(anchor="w", padx=6)
        ttk.Label(
            self.discovery_tab,
            text="Unattached TOMLs (attachment is a later stage)",
        ).pack(anchor="w", padx=6, pady=(8, 0))
        self.toml_discovery_tree = self._tree(
            self.discovery_tab, ("status", "sha256", "firebird_path")
        )

    def _build_intake(self) -> None:
        controls = ttk.Frame(self.intake_tab)
        controls.pack(fill="x")
        self.assigned_type = tk.StringVar(value="unknown")
        ttk.Combobox(
            controls,
            textvariable=self.assigned_type,
            values=("ba", "fight", "other", "unknown"),
            state="readonly",
            width=12,
        ).pack(side="left", padx=6, pady=6)
        ttk.Button(
            controls, text="Set type on selected", command=self._set_type
        ).pack(side="left", padx=6)
        ttk.Button(
            controls, text="Register selected", command=self._register_selected
        ).pack(side="left", padx=6)
        self.intake_tree = self._tree(
            self.intake_tab,
            ("video_type", "status", "firebird_path", "video_id"),
        )

    def _build_preview(self) -> None:
        controls = ttk.Frame(self.preview_tab)
        controls.pack(fill="x")
        ttk.Button(
            controls, text="Generate/download selected still",
            command=lambda: self._prepare_still(False)
        ).pack(side="left", padx=6, pady=6)
        ttk.Button(
            controls, text="Refresh downloaded still",
            command=lambda: self._prepare_still(True)
        ).pack(side="left", padx=6)
        ttk.Button(
            controls, text="Clear disposable cache", command=self._clear_cache
        ).pack(side="left", padx=6)
        self.authoritative_path = tk.StringVar(
            value="Select a registered video on the Register videos tab."
        )
        ttk.Label(
            self.preview_tab,
            textvariable=self.authoritative_path,
            wraplength=1100,
        ).pack(anchor="w", padx=6)
        self.image_label = ttk.Label(
            self.preview_tab, text="No verified still downloaded."
        )
        self.image_label.pack(fill="both", expand=True, padx=6, pady=6)

    def _load_profile(self) -> None:
        try:
            profile = self.profile_store.load()
        except ValueError as error:
            messagebox.showerror("Connection profile", str(error))
            return
        if profile is None:
            return
        self.host.set(profile.host)
        self.user.set(profile.user or "")
        self.remote_command.set(profile.remote_command)
        self.remote_config.set(profile.remote_config_path)
        self.status.set("Saved connection loaded. Select Test and save.")

    def _profile(self) -> ConnectionProfile:
        return ConnectionProfile.from_mapping(
            {
                "host": self.host.get(),
                "user": self.user.get() or None,
                "remote_command": self.remote_command.get(),
                "remote_config_path": self.remote_config.get(),
            }
        )

    def _require_service(self) -> RemoteIntakeService:
        if self.service is None:
            raise RuntimeError("Test the Firebird connection first.")
        return self.service

    def _run(self, description: str, operation: Any) -> Any:
        self.status.set(description)
        self.root.update_idletasks()
        try:
            result = operation()
        except BatchRegistrationError:
            raise
        except Exception as error:
            self.status.set(f"Error: {error}")
            messagebox.showerror("IDtracker Workflow Manager", str(error))
            return None
        return result

    def _connect(self) -> None:
        def operation() -> dict[str, Any]:
            profile = self._profile()
            service = RemoteIntakeService.from_profile(
                profile, cache_directory=self.cache_directory
            )
            health = service.check_connection()
            self.profile_store.save(profile)
            self.service = service
            return health

        health = self._run("Testing Firebird SSH connection…", operation)
        if health:
            self.status.set(
                "Connected as "
                f"{health['authenticated_user']} using protocol "
                f"{health['protocol_version']}."
            )
            self._browse(None)

    def _browse(self, remote_path: str | None) -> None:
        result = self._run(
            "Loading server-approved directory…",
            lambda: self._require_service().browse(remote_path),
        )
        if result is None:
            return
        self.browser_tree.delete(*self.browser_tree.get_children())
        self.browser_rows.clear()
        self.browser_path.set(result.get("path") or "Server-approved roots")
        for entry in result.get("entries", []):
            item = self.browser_tree.insert(
                "", "end",
                values=(entry["name"], entry["kind"], entry["path"]),
            )
            self.browser_rows[item] = entry
        self.status.set("Remote directory loaded.")

    def _open_selected(self) -> None:
        selection = self.browser_tree.selection()
        if len(selection) != 1:
            messagebox.showinfo("Browse", "Select one directory or root.")
            return
        row = self.browser_rows[selection[0]]
        if row["kind"] not in {"directory", "root"}:
            messagebox.showinfo("Browse", "The selected item is a video.")
            return
        self._browse(row["path"])

    def _queue_video(self, path: str) -> None:
        if path in (row["video_path"] for row in self.intake_rows.values()):
            return
        item = self.intake_tree.insert(
            "", "end", values=("unknown", "Not registered", path, "")
        )
        self.intake_rows[item] = {
            "video_path": path,
            "video_type": "unknown",
            "video_id": None,
        }

    def _add_selected(self) -> None:
        for item in self.browser_tree.selection():
            row = self.browser_rows[item]
            if row["kind"] == "video":
                self._queue_video(row["path"])
        self.notebook.select(self.intake_tab)

    def _scan(self) -> None:
        result = self._run(
            "Scanning approved Firebird roots…",
            lambda: self._require_service().scan_and_list(),
        )
        if result is not None:
            self._show_queues(result)
            scan = result["scan"]
            self.status.set(
                f"Scan complete: {scan['discovered_count']} discovered, "
                f"{scan['changed_count']} changed, "
                f"{scan['unstable_count']} unstable, "
                f"{scan['issue_count']} issues."
            )

    def _refresh_queues(self) -> None:
        result = self._run(
            "Refreshing discovery queues…",
            lambda: self._require_service().list_discovery_queues(),
        )
        if result is not None:
            self._show_queues(result)
            self.status.set("Discovery queues refreshed.")

    def _show_queues(self, result: dict[str, Any]) -> None:
        self.video_discovery_tree.delete(
            *self.video_discovery_tree.get_children()
        )
        for row in result["videos"]:
            self.video_discovery_tree.insert(
                "", "end",
                values=(row["discovery_status"], row["canonical_path"]),
            )
        self.toml_discovery_tree.delete(
            *self.toml_discovery_tree.get_children()
        )
        for row in result["tomls"]:
            self.toml_discovery_tree.insert(
                "", "end",
                values=(
                    row["discovery_status"],
                    row.get("content_hash") or "",
                    row["canonical_path"],
                ),
            )

    def _add_discovered(self) -> None:
        for item in self.video_discovery_tree.selection():
            values = self.video_discovery_tree.item(item, "values")
            self._queue_video(str(values[1]))
        self.notebook.select(self.intake_tab)

    def _set_type(self) -> None:
        for item in self.intake_tree.selection():
            row = self.intake_rows[item]
            row["video_type"] = self.assigned_type.get()
            values = list(self.intake_tree.item(item, "values"))
            values[0] = row["video_type"]
            self.intake_tree.item(item, values=values)

    def _register_selected(self) -> None:
        selected = list(self.intake_tree.selection())
        registrations = [
            VideoRegistration(
                self.intake_rows[item]["video_path"],
                self.intake_rows[item]["video_type"],
            )
            for item in selected
        ]
        try:
            results = self._run(
                "Registering selected videos on Firebird…",
                lambda: self._require_service().register_videos(registrations),
            )
        except BatchRegistrationError as error:
            self._apply_registration_results(
                selected[: len(error.completed)], error.completed
            )
            self.status.set(
                f"Stopped after {len(error.completed)} successful "
                f"registration(s); failed at {error.failed.video_path}."
            )
            messagebox.showerror(
                "Registration stopped",
                f"{error}\n\nAlready confirmed on Firebird: "
                f"{len(error.completed)}. These results remain visible.",
            )
            return
        if results is None:
            return
        self._apply_registration_results(selected, results)
        self.status.set(f"Registered {len(results)} video(s) on Firebird.")

    def _apply_registration_results(
        self, selected: list[str], results: list[dict[str, Any]]
    ) -> None:
        for item, result in zip(selected, results):
            self.intake_rows[item]["video_id"] = result["video_id"]
            self.intake_tree.item(
                item,
                values=(
                    result["video_type"],
                    "Registered",
                    result["video_path"],
                    result["video_id"],
                ),
            )

    def _selected_registered_video(self) -> dict[str, Any]:
        selection = self.intake_tree.selection()
        if len(selection) != 1:
            raise ValueError("Select one registered video.")
        row = self.intake_rows[selection[0]]
        if not row["video_id"]:
            raise ValueError("Register the selected video first.")
        return row

    def _prepare_still(self, force_refresh: bool) -> None:
        result = self._run(
            "Generating and downloading a verified still…",
            lambda: self._require_service().prepare_still(
                self._selected_registered_video()["video_id"],
                force_refresh=force_refresh,
            ),
        )
        if result is None:
            return
        image = tk.PhotoImage(file=str(result.local_cache_path))
        factor = max(
            1,
            (image.width() + 999) // 1000,
            (image.height() + 599) // 600,
        )
        if factor > 1:
            image = image.subsample(factor, factor)
        self.preview_image = image
        self.current_preview_video_id = result.video_id
        self.image_label.configure(image=image, text="")
        self.authoritative_path.set(
            f"Video: {result.video_path}\n"
            f"Firebird still: {result.remote_still_path}\n"
            f"SHA-256: {result.still_sha256} | frame {result.frame_number}\n"
            f"Disposable Mac copy: {result.local_cache_path}"
        )
        self.notebook.select(self.preview_tab)
        self.status.set("Verified still downloaded and displayed.")

    def _clear_cache(self) -> None:
        removed = self._run(
            "Clearing disposable cache…",
            lambda: self._require_service().cache.clear(),
        )
        if removed is not None:
            self.preview_image = None
            self.current_preview_video_id = None
            self.image_label.configure(
                image="", text="No verified still downloaded."
            )
            self.status.set(
                f"Removed {removed} cached file(s). Firebird was untouched."
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile", type=Path, default=default_profile_path()
    )
    parser.add_argument(
        "--cache", type=Path, default=default_cache_directory()
    )
    args = parser.parse_args(argv)
    root = tk.Tk()
    RemoteIntakeApp(
        root,
        profile_store=ConnectionProfileStore(args.profile),
        cache_directory=args.cache,
    )
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
