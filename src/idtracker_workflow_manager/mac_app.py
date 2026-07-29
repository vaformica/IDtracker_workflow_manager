"""Tkinter macOS client for remote Firebird video intake and still review."""

from __future__ import annotations

import argparse
from pathlib import Path
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

from .mac_client import (
    BatchRegistrationError,
    ConnectionProfile,
    ConnectionProfileStore,
    RemoteIntakeService,
    StillPreview,
    VideoRegistration,
    default_cache_directory,
    default_profile_path,
    find_local_tomls,
    filename_for_display,
    layout_position_count,
    layout_position_labels,
    selected_position_labels,
    table_row_matches_query,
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
        self.pipeline_full_image: tk.PhotoImage | None = None
        self.current_preview_video_id: str | None = None
        self.current_preview: StillPreview | None = None
        self.toml_sources: dict[str, dict[str, Any]] = {}
        self.discovery_rows: dict[str, dict[str, Any]] = {}
        self.workspace_rows: dict[str, dict[str, Any]] = {}
        self.workspace_node_candidates: dict[str, dict[str, Any]] = {}
        self.workspace_toml_nodes: dict[str, dict[str, Any]] = {}
        self.active_target_labels: set[str] = set()
        self.session_browser_rows: dict[str, dict[str, Any]] = {}
        self.session_folder_rows: dict[str, dict[str, Any]] = {}
        self.session_video_rows: dict[str, dict[str, Any]] = {}
        self.session_review: dict[str, Any] | None = None
        self.session_cell_variables: dict[str, tk.BooleanVar] = {}
        self.session_toml_variables: list[tuple[tk.BooleanVar, dict[str, Any]]] = []
        self._advanced_tabs_added = False
        self.workspace_result: dict[str, list[dict[str, Any]]] = {}
        self._tree_search_state: dict[str, dict[str, Any]] = {}
        self.current_toml_inspection: dict[str, Any] | None = None
        self.position_variables: list[
            tuple[tk.BooleanVar, tk.StringVar]
        ] = []
        self.selected_video_name = tk.StringVar(
            value="Selected video: choose a row below."
        )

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
        self.pipeline_tab = ttk.Frame(self.notebook)
        self.session_browser_tab = ttk.Frame(self.notebook)
        self.browser_tab = ttk.Frame(self.notebook)
        self.workspace_tab = ttk.Frame(self.notebook)
        self.discovery_tab = ttk.Frame(self.notebook)
        self.intake_tab = ttk.Frame(self.notebook)
        self.preview_tab = ttk.Frame(self.notebook)
        self.targets_tab = ttk.Frame(self.notebook)
        self.toml_tab = ttk.Frame(self.notebook)
        self.legacy_tab = ttk.Frame(self.notebook)
        self.notebook.add(self.pipeline_tab, text="Needs attention")
        self._build_pipeline_workspace()
        self._build_session_browser()
        self._build_workspace()
        self._build_browser()
        self._build_intake()
        self._build_preview()
        self._build_targets()
        self._build_legacy_review()

    def _tree(
        self,
        parent: ttk.Frame,
        columns: tuple[str, ...],
        *,
        selectmode: str = "extended",
    ) -> ttk.Treeview:
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, padx=6, pady=6)
        search_row = ttk.Frame(frame)
        search_row.grid(row=0, column=0, columnspan=2, sticky="ew")
        search_variable = tk.StringVar()
        ttk.Label(search_row, text="Search:").pack(side="left")
        ttk.Entry(search_row, textvariable=search_variable, width=36).pack(
            side="left", fill="x", expand=True, padx=(4, 0)
        )
        table_frame = ttk.Frame(frame)
        table_frame.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(4, 0))
        frame.rowconfigure(1, weight=1)
        frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        tree = ttk.Treeview(
            table_frame,
            columns=columns,
            show="headings",
            selectmode=selectmode,
        )
        for column in columns:
            tree.heading(column, text=column.replace("_", " ").title())
            tree.column(column, width=180, stretch=True)
        vertical = tk.Scrollbar(
            table_frame, orient="vertical", command=tree.yview,
            width=18, relief="sunken", borderwidth=1,
        )
        horizontal = tk.Scrollbar(
            table_frame, orient="horizontal", command=tree.xview,
            width=18, relief="sunken", borderwidth=1,
        )
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self._tree_search_state[str(tree)] = {
            "query": search_variable,
            "rows": [],
        }
        search_variable.trace_add(
            "write", lambda *_: self._filter_tree(tree)
        )
        return tree

    def _clear_tree(self, tree: ttk.Treeview) -> None:
        """Remove every row, including rows hidden by a table search."""

        state = self._tree_search_state[str(tree)]
        for item, _ in state["rows"]:
            if tree.exists(item):
                tree.delete(item)
        state["rows"].clear()

    def _insert_tree_row(
        self, tree: ttk.Treeview, values: tuple[object, ...]
    ) -> str:
        """Insert a searchable row and apply the current table filter."""

        item = tree.insert("", "end", values=values)
        self._tree_search_state[str(tree)]["rows"].append((item, values))
        self._filter_tree(tree)
        return item

    def _update_tree_row(
        self, tree: ttk.Treeview, item: str, values: tuple[object, ...]
    ) -> None:
        """Update a row while keeping its searchable values current."""

        tree.item(item, values=values)
        state = self._tree_search_state[str(tree)]
        state["rows"] = [
            (saved_item, values if saved_item == item else saved_values)
            for saved_item, saved_values in state["rows"]
        ]
        self._filter_tree(tree)

    def _remove_tree_row(self, tree: ttk.Treeview, item: str) -> None:
        """Remove one visible or search-hidden table row."""

        if tree.exists(item):
            tree.delete(item)
        state = self._tree_search_state[str(tree)]
        state["rows"] = [
            (saved_item, saved_values)
            for saved_item, saved_values in state["rows"]
            if saved_item != item
        ]

    def _filter_tree(self, tree: ttk.Treeview) -> None:
        """Hide nonmatching rows without losing them or their selection IDs."""

        state = self._tree_search_state[str(tree)]
        query = state["query"].get()
        for item, values in state["rows"]:
            if tree.exists(item):
                tree.detach(item)
        for item, values in state["rows"]:
            if tree.exists(item) and table_row_matches_query(values, query):
                tree.move(item, "", "end")

    def _build_pipeline_workspace(self) -> None:
        header = ttk.Frame(self.pipeline_tab)
        header.pack(fill="x", padx=8, pady=8)
        ttk.Label(header, text="Needs attention", font=("TkDefaultFont", 13, "bold")).pack(side="left")
        ttk.Button(header, text="Refresh queue", command=self._refresh_pipeline).pack(side="left", padx=8)
        ttk.Button(header, text="Advanced/Admin…", command=self._show_advanced_tabs).pack(side="right")
        self.pipeline_query = tk.StringVar()
        ttk.Entry(header, textvariable=self.pipeline_query, width=28).pack(side="right", padx=(4, 12))
        ttk.Label(header, text="Search:").pack(side="right")
        self.pipeline_query.trace_add("write", lambda *_: self._render_pipeline_rows())
        self.pipeline_status = tk.StringVar(value="Connect to load central Firebird drop locations.")
        ttk.Label(self.pipeline_tab, textvariable=self.pipeline_status, wraplength=1150).pack(anchor="w", padx=8)
        body = ttk.PanedWindow(self.pipeline_tab, orient="horizontal")
        body.pack(fill="both", expand=True, padx=8, pady=8)
        queue_panel = ttk.LabelFrame(body, text="Videos needing work")
        review_panel = ttk.LabelFrame(body, text="Selected video")
        body.add(queue_panel, weight=2)
        body.add(review_panel, weight=3)
        review_canvas = tk.Canvas(review_panel, highlightthickness=0)
        review_scrollbar = ttk.Scrollbar(
            review_panel, orient="vertical", command=review_canvas.yview
        )
        review_canvas.configure(yscrollcommand=review_scrollbar.set)
        review_canvas.pack(side="left", fill="both", expand=True)
        review_scrollbar.pack(side="right", fill="y")
        review_content = ttk.Frame(review_canvas)
        review_content_window = review_canvas.create_window(
            (0, 0), window=review_content, anchor="nw"
        )
        review_content.bind(
            "<Configure>",
            lambda _: review_canvas.configure(scrollregion=review_canvas.bbox("all")),
        )
        review_canvas.bind(
            "<Configure>",
            lambda event: review_canvas.itemconfigure(
                review_content_window, width=event.width
            ),
        )
        self.pipeline_tree = self._session_list(queue_panel, ("session", "video", "status", "next"))
        self.pipeline_tree.bind("<<TreeviewSelect>>", lambda _: self._open_pipeline_item())
        self.pipeline_rows: dict[str, dict[str, Any]] = {}
        self.pipeline_items: list[dict[str, Any]] = []
        self.pipeline_title = tk.StringVar(value="Select one video from the queue.")
        ttk.Label(review_content, textvariable=self.pipeline_title, wraplength=700, font=("TkDefaultFont", 12, "bold")).pack(anchor="w", padx=8, pady=6)
        self.pipeline_image = ttk.Label(
            review_content,
            text="Still will load without blocking the window. Click it to open full screen.",
            cursor="hand2",
        )
        self.pipeline_image.pack(fill="both", expand=True, padx=8, pady=4)
        self.pipeline_image.bind("<Button-1>", lambda _: self._open_fullscreen_still())
        type_row = ttk.Frame(review_content); type_row.pack(fill="x", padx=8, pady=4)
        ttk.Label(type_row, text="Video type:").pack(side="left")
        self.pipeline_type = tk.StringVar(value="fight")
        picker = ttk.Combobox(type_row, textvariable=self.pipeline_type, values=("ba", "fight"), state="readonly", width=10)
        picker.pack(side="left", padx=6); picker.bind("<<ComboboxSelected>>", lambda _: self._render_pipeline_review())
        controls = ttk.Frame(review_content); controls.pack(fill="x", padx=8)
        ttk.Button(controls, text="Check all", command=lambda: self._set_pipeline_cells(True)).pack(side="left")
        ttk.Button(controls, text="Uncheck all", command=lambda: self._set_pipeline_cells(False)).pack(side="left", padx=6)
        self.pipeline_cells_frame = ttk.LabelFrame(review_content, text="Occupied cells")
        self.pipeline_cells_frame.pack(fill="x", padx=8, pady=5)
        self.pipeline_tomls_frame = ttk.LabelFrame(review_content, text="TOMLs found for this video")
        self.pipeline_tomls_frame.pack(fill="both", expand=True, padx=8, pady=5)
        self.pipeline_summary = tk.StringVar(value="Nothing is saved until you choose Save setup.")
        ttk.Label(review_content, textvariable=self.pipeline_summary, wraplength=700).pack(anchor="w", padx=8)
        footer = ttk.Frame(review_content); footer.pack(fill="x", padx=8, pady=8)
        save_button = ttk.Button(
            footer, text="Save setup", command=lambda: self._save_pipeline_setup(False)
        )
        save_button.pack(side="left")
        save_next_button = ttk.Button(
            footer,
            text="Save and next video",
            command=lambda: self._save_pipeline_setup(True),
        )
        save_next_button.pack(side="left", padx=6)
        self.pipeline_save_buttons = (save_button, save_next_button)
        self.pipeline_review: dict[str, Any] | None = None
        self.pipeline_loading_video_path: str | None = None
        self.pipeline_saving = False
        self.pipeline_cell_variables: dict[str, tk.BooleanVar] = {}
        self.pipeline_toml_variables: list[tuple[tk.BooleanVar, dict[str, Any]]] = []

    def _refresh_pipeline(self) -> None:
        items = self._run("Reading central Firebird drop locations…", lambda: self._require_service().pipeline_queue())
        if items is not None:
            self.pipeline_items = items
            self._render_pipeline_rows()
            self.pipeline_status.set(f"{len(items)} video(s) found. Select a row to review its next action.")

    def _render_pipeline_rows(self) -> None:
        if not hasattr(self, "pipeline_tree"):
            return
        query = self.pipeline_query.get().casefold().strip()
        self.pipeline_rows.clear()
        for item in self.pipeline_tree.get_children(): self.pipeline_tree.delete(item)
        for row in self.pipeline_items:
            values = (row["session"], row["video_filename"], row["state"], row["next_action"])
            if query and not table_row_matches_query(values, query): continue
            item = self.pipeline_tree.insert("", "end", values=values)
            self.pipeline_rows[item] = row

    def _open_pipeline_item(self) -> None:
        selection = self.pipeline_tree.selection()
        if len(selection) != 1:
            return
        row = self.pipeline_rows[selection[0]]
        # A previously displayed draft must never be saved while a new video is
        # still being read from Firebird.
        self.pipeline_review = None
        self.pipeline_loading_video_path = row["video_path"]
        self.pipeline_full_image = None
        self.pipeline_cell_variables = {}
        self.pipeline_toml_variables = []
        for frame in (self.pipeline_cells_frame, self.pipeline_tomls_frame):
            for child in frame.winfo_children():
                child.destroy()
        self.pipeline_summary.set("Searching Firebird TOMLs; setup cannot be saved yet.")
        self.pipeline_title.set(f"{row['video_filename']} — searching central TOMLs…")
        self.pipeline_image.configure(image="", text="Preparing verified still on Firebird…")
        threading.Thread(target=self._load_pipeline_item, args=(row,), daemon=True).start()

    def _load_pipeline_item(self, row: dict[str, Any]) -> None:
        try:
            review = self._require_service().review_video_setup(row["video_path"])
        except Exception as error:
            message = f"Could not load TOML suggestions: {error}"
            self.root.after(0, lambda: self.pipeline_title.set(message))
            return

        def show_review() -> None:
            if self.pipeline_loading_video_path != row["video_path"]:
                return
            self.pipeline_review = review
            self.pipeline_type.set(review["video_type"] if review["video_type"] in {"ba", "fight"} else "fight")
            self.pipeline_title.set(f"{review['video_filename']} — {row['state']}. Next: {row['next_action']}")
            self._render_pipeline_review()

        self.root.after(0, show_review)
        self._load_pipeline_still(row["video_path"])

    def _load_pipeline_still(self, video_path: str) -> None:
        try:
            preview = self._require_service().prepare_review_still(video_path)
        except Exception as error:
            message = f"Still unavailable: {error}"
            self.root.after(
                0,
                lambda: (
                    self.pipeline_image.configure(text=message)
                    if self.pipeline_loading_video_path == video_path
                    else None
                ),
            )
            return
        def show() -> None:
            if self.pipeline_loading_video_path != video_path:
                return
            image = tk.PhotoImage(file=str(preview.local_cache_path))
            self.pipeline_full_image = image
            factor = max(1, (image.width() + 799) // 800, (image.height() + 459) // 460)
            self.preview_image = image.subsample(factor, factor) if factor > 1 else image
            self.pipeline_image.configure(image=self.preview_image, text="")
        self.root.after(0, show)

    def _render_pipeline_review(self) -> None:
        if self.pipeline_review is None: return
        for frame in (self.pipeline_cells_frame, self.pipeline_tomls_frame):
            for child in frame.winfo_children(): child.destroy()
        selected = {row["cell_label"] for row in self.pipeline_review["cells"] if row["selected"]}
        self.pipeline_cell_variables = {}
        labels = layout_position_labels(self.pipeline_type.get())
        for index, label in enumerate(labels):
            variable = tk.BooleanVar(value=label in selected)
            variable.trace_add("write", lambda *_: self._update_pipeline_summary())
            self.pipeline_cell_variables[label] = variable
            row, column = divmod(index, 5)
            ttk.Checkbutton(self.pipeline_cells_frame, text=label, variable=variable).grid(row=row, column=column, sticky="w", padx=12, pady=3)
        self.pipeline_toml_variables = []
        for toml in self.pipeline_review["tomls"]:
            if toml["status"] == "Suggested":
                variable = tk.BooleanVar(value=False)
                variable.trace_add("write", lambda *_: self._update_pipeline_summary())
                ttk.Checkbutton(self.pipeline_tomls_frame, text=f"{toml['suggested_cell_label']}: {toml['toml_filename']} — suggested", variable=variable, wraplength=650).pack(anchor="w", padx=6, pady=2)
                self.pipeline_toml_variables.append((variable, toml))
            else:
                ttk.Label(self.pipeline_tomls_frame, text=f"{toml['toml_filename']} — {toml['status']}", wraplength=650).pack(anchor="w", padx=6, pady=2)
        if not self.pipeline_review["tomls"]: ttk.Label(self.pipeline_tomls_frame, text="No TOMLs referencing this video were found.").pack(anchor="w", padx=6, pady=5)
        self._update_pipeline_summary()

    def _set_pipeline_cells(self, value: bool) -> None:
        for variable in self.pipeline_cell_variables.values(): variable.set(value)

    def _update_pipeline_summary(self) -> None:
        selected = {label for label, variable in self.pipeline_cell_variables.items() if variable.get()}
        matched = {toml["suggested_cell_label"] for variable, toml in self.pipeline_toml_variables if variable.get()}
        self.pipeline_summary.set(f"{len(selected)} cells selected · {len(matched)} TOML matches approved in this draft · {len(selected - matched)} still need a TOML. Save records only these explicit choices.")

    def _save_pipeline_setup(self, next_video: bool) -> None:
        if self.pipeline_review is None or self.pipeline_saving:
            return
        cells = [label for label, variable in self.pipeline_cell_variables.items() if variable.get()]
        attachments = [{"cell_label": toml["suggested_cell_label"], "toml_path": toml["toml_path"]} for variable, toml in self.pipeline_toml_variables if variable.get()]
        video_path = self.pipeline_review["video_path"]
        video_type = self.pipeline_type.get()
        self.pipeline_saving = True
        for button in self.pipeline_save_buttons:
            button.configure(state="disabled")
        self.status.set("Saving reviewed setup on Firebird…")
        self.pipeline_summary.set("Saving on Firebird. You can keep using the window; this setup cannot be saved twice.")
        threading.Thread(
            target=self._save_pipeline_setup_on_firebird,
            args=(video_path, video_type, cells, attachments, next_video),
            daemon=True,
        ).start()

    def _save_pipeline_setup_on_firebird(
        self,
        video_path: str,
        video_type: str,
        cells: list[str],
        attachments: list[dict[str, str]],
        next_video: bool,
    ) -> None:
        try:
            service = self._require_service()
            service.approve_video_setup(
                video_path=video_path,
                video_type=video_type,
                cell_labels=cells,
                toml_attachments=attachments,
            )
            items = service.pipeline_queue()
        except Exception as error:
            message = str(error)
            self.root.after(
                0,
                lambda: self._finish_pipeline_save_error(message),
            )
            return
        self.root.after(
            0,
            lambda: self._finish_pipeline_save(
                video_path, items, next_video
            ),
        )

    def _finish_pipeline_save_error(self, message: str) -> None:
        self.pipeline_saving = False
        for button in self.pipeline_save_buttons:
            button.configure(state="normal")
        self.status.set(f"Error saving setup: {message}")
        messagebox.showerror("IDtracker Workflow Manager", message)
        self._update_pipeline_summary()

    def _finish_pipeline_save(
        self, saved_video_path: str, items: list[dict[str, Any]], next_video: bool
    ) -> None:
        self.pipeline_saving = False
        for button in self.pipeline_save_buttons:
            button.configure(state="normal")
        self.pipeline_items = items
        self._render_pipeline_rows()
        self.pipeline_status.set(
            f"Setup saved. {len(items)} video(s) remain in the central queue."
        )
        self.status.set("Setup saved on Firebird.")
        if not next_video:
            return
        for item in self.pipeline_tree.get_children():
            if self.pipeline_rows[item]["video_path"] != saved_video_path:
                self.pipeline_tree.selection_set(item)
                self._open_pipeline_item()
                return
        self.pipeline_title.set("Setup saved. No other video is currently in the queue.")

    def _open_fullscreen_still(self) -> None:
        image = self.pipeline_full_image or self.preview_image
        if image is None:
            return
        dialog = tk.Toplevel(self.root); dialog.title("Verified still — click to close"); dialog.attributes("-fullscreen", True)
        label = ttk.Label(dialog, image=image)
        label.image = image
        label.pack(fill="both", expand=True)
        label.bind("<Button-1>", lambda _: dialog.destroy())
        dialog.bind("<Escape>", lambda _: dialog.destroy())

    def _session_list(self, parent: ttk.Frame, headings: tuple[str, ...]) -> ttk.Treeview:
        """Create one visible, scrollable Finder-style column."""

        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, padx=3, pady=3)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        tree = ttk.Treeview(frame, columns=headings, show="headings", selectmode="browse")
        for heading in headings:
            tree.heading(heading, text=heading.replace("_", " ").title())
            tree.column(heading, width=150, stretch=True)
        vertical = tk.Scrollbar(frame, orient="vertical", command=tree.yview, width=18)
        horizontal = tk.Scrollbar(frame, orient="horizontal", command=tree.xview, width=18)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        return tree

    def _build_session_browser(self) -> None:
        header = ttk.Frame(self.session_browser_tab)
        header.pack(fill="x", padx=8, pady=8)
        ttk.Label(header, text="Browse Firebird", font=("TkDefaultFont", 13, "bold")).pack(side="left")
        ttk.Button(header, text="Refresh inventory", command=self._refresh_session_browser).pack(side="left", padx=10)
        ttk.Button(header, text="Advanced/Admin…", command=self._show_advanced_tabs).pack(side="right")
        self.session_video_query = tk.StringVar()
        ttk.Entry(header, textvariable=self.session_video_query, width=24).pack(side="right", padx=(4, 10))
        ttk.Label(header, text="Search MP4s:").pack(side="right")
        self.session_video_query.trace_add("write", lambda *_: self._render_session_videos())
        self.session_browser_status = tk.StringVar(value="Connect, then choose an approved Firebird root.")
        ttk.Label(self.session_browser_tab, textvariable=self.session_browser_status, wraplength=1150).pack(anchor="w", padx=8)
        browser = ttk.PanedWindow(self.session_browser_tab, orient="horizontal")
        browser.pack(fill="both", expand=True, padx=8, pady=8)
        roots = ttk.LabelFrame(browser, text="1. Firebird roots")
        folders = ttk.LabelFrame(browser, text="2. Folders / sessions")
        videos = ttk.LabelFrame(browser, text="3. MP4s")
        review = ttk.LabelFrame(browser, text="4. Review selected video")
        browser.add(roots, weight=1)
        browser.add(folders, weight=2)
        browser.add(videos, weight=3)
        browser.add(review, weight=4)
        self.session_root_tree = self._session_list(roots, ("folder",))
        self.session_folder_tree = self._session_list(folders, ("folder",))
        self.session_video_tree = self._session_list(videos, ("video", "status", "cells", "tomls"))
        self.session_root_tree.bind("<<TreeviewSelect>>", lambda _: self._open_session_root())
        self.session_folder_tree.bind("<<TreeviewSelect>>", lambda _: self._open_session_folder())
        self.session_video_tree.bind("<<TreeviewSelect>>", lambda _: self._open_session_video())
        for tree, callback in (
            (self.session_root_tree, self._open_session_root),
            (self.session_folder_tree, self._open_session_folder),
            (self.session_video_tree, self._open_session_video),
        ):
            tree.bind("<Double-1>", lambda _, action=callback: action())
        folder_actions = ttk.Frame(folders)
        folder_actions.pack(fill="x", padx=4, pady=(0, 4))
        self.session_path = tk.StringVar(value="")
        ttk.Button(folder_actions, text="Up", command=self._session_go_up).pack(side="left")
        ttk.Label(folder_actions, textvariable=self.session_path, wraplength=280).pack(side="left", padx=6)

        self.session_review_title = tk.StringVar(value="Choose an MP4 to review its proposed cells and TOMLs.")
        ttk.Label(review, textvariable=self.session_review_title, wraplength=450, font=("TkDefaultFont", 11, "bold")).pack(anchor="w", padx=6, pady=5)
        self.session_review_image = ttk.Label(review, text="No verified still loaded.")
        self.session_review_image.pack(fill="both", expand=False, padx=6, pady=4)
        type_row = ttk.Frame(review)
        type_row.pack(fill="x", padx=6, pady=4)
        ttk.Label(type_row, text="Video type:").pack(side="left")
        self.session_review_type = tk.StringVar(value="unknown")
        type_picker = ttk.Combobox(type_row, textvariable=self.session_review_type, values=("ba", "fight"), state="readonly", width=10)
        type_picker.pack(side="left", padx=5)
        type_picker.bind("<<ComboboxSelected>>", lambda _: self._populate_session_review())
        self.session_cells_frame = ttk.LabelFrame(review, text="Occupied cells — review draft")
        self.session_cells_frame.pack(fill="x", padx=6, pady=4)
        self.session_tomls_frame = ttk.LabelFrame(review, text="TOMLs — select a suggested match to approve")
        self.session_tomls_frame.pack(fill="both", expand=True, padx=6, pady=4)
        self.session_review_summary = tk.StringVar(value="Nothing has been approved or changed.")
        ttk.Label(review, textvariable=self.session_review_summary, wraplength=450).pack(anchor="w", padx=6, pady=4)
        review_actions = ttk.Frame(review)
        review_actions.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Button(review_actions, text="Approve setup", command=self._approve_session_setup).pack(side="left")
        ttk.Button(review_actions, text="Discard / reload", command=self._reload_session_review).pack(side="left", padx=6)

    def _show_advanced_tabs(self) -> None:
        if not self._advanced_tabs_added:
            for tab, name in (
                (self.workspace_tab, "Prototype session finder"),
                (self.browser_tab, "Advanced browser"),
                (self.intake_tab, "Video records"),
                (self.preview_tab, "Still tools"),
                (self.targets_tab, "Target history"),
                (self.legacy_tab, "Existing data review"),
            ):
                self.notebook.add(tab, text=name)
            self._advanced_tabs_added = True
        self.notebook.select(self.browser_tab)

    def _refresh_session_browser(self) -> None:
        result = self._run("Loading approved Firebird roots…", lambda: self._require_service().browse_session())
        if result is None:
            return
        self.session_browser_rows.clear()
        for item in self.session_root_tree.get_children():
            self.session_root_tree.delete(item)
        for entry in result["directories"]:
            item = self.session_root_tree.insert("", "end", values=(entry["name"],))
            self.session_browser_rows[item] = entry
        self.session_browser_status.set("Choose a root, then browse folders and MP4s. Browsing is read-only.")

    def _open_session_root(self) -> None:
        selection = self.session_root_tree.selection()
        if len(selection) == 1:
            self._load_session_directory(self.session_browser_rows[selection[0]]["path"])

    def _open_session_folder(self) -> None:
        selection = self.session_folder_tree.selection()
        if len(selection) == 1:
            self._load_session_directory(self.session_folder_rows[selection[0]]["path"])

    def _session_go_up(self) -> None:
        current = getattr(self, "session_browser_directory", None)
        if current and current.get("parent_path"):
            self._load_session_directory(current["parent_path"])

    def _load_session_directory(self, path: str) -> None:
        result = self._run("Browsing Firebird folder…", lambda: self._require_service().browse_session(path))
        if result is None:
            return
        self.session_browser_directory = result
        self.session_path.set(result["path"])
        self.session_folder_rows.clear()
        self.session_video_rows.clear()
        for tree in (self.session_folder_tree, self.session_video_tree):
            for item in tree.get_children():
                tree.delete(item)
        for entry in result["directories"]:
            item = self.session_folder_tree.insert("", "end", values=(entry["name"],))
            self.session_folder_rows[item] = entry
        self._render_session_videos()
        self.session_browser_status.set(f"{len(result['directories'])} folder(s), {len(result['videos'])} MP4(s) in {result['path']}. Select one MP4 to review it.")

    def _render_session_videos(self) -> None:
        if not hasattr(self, "session_browser_directory"):
            return
        query = self.session_video_query.get().strip().casefold()
        self.session_video_rows.clear()
        for item in self.session_video_tree.get_children():
            self.session_video_tree.delete(item)
        for row in self.session_browser_directory.get("videos", []):
            if query and query not in row["video_filename"].casefold() and query not in row["workflow_status"].casefold():
                continue
            item = self.session_video_tree.insert(
                "", "end", values=(row["video_filename"], row["workflow_status"], row["selected_cells"], row["attached_tomls"])
            )
            self.session_video_rows[item] = row

    def _open_session_video(self) -> None:
        selection = self.session_video_tree.selection()
        if len(selection) != 1:
            return
        row = self.session_video_rows[selection[0]]
        review = self._run("Loading setup suggestions…", lambda: self._require_service().review_video_setup(row["video_path"]))
        if review is None:
            return
        self.session_review = review
        self.session_review_type.set(review["video_type"] if review["video_type"] in {"ba", "fight"} else "fight")
        self.session_review_title.set(f"{review['video_filename']} — {row['workflow_status']} ({review['type_evidence']})")
        still = self._run("Loading verified still…", lambda: self._require_service().prepare_review_still(row["video_path"]))
        if still is not None:
            image = tk.PhotoImage(file=str(still.local_cache_path))
            factor = max(1, (image.width() + 439) // 440, (image.height() + 329) // 330)
            if factor > 1:
                image = image.subsample(factor, factor)
            self.preview_image = image
            self.session_review_image.configure(image=image, text="")
        self._populate_session_review()

    def _populate_session_review(self) -> None:
        if self.session_review is None:
            return
        for frame in (self.session_cells_frame, self.session_tomls_frame):
            for child in frame.winfo_children():
                child.destroy()
        existing = {row["cell_label"] for row in self.session_review["cells"] if row["selected"]}
        self.session_cell_variables = {}
        for index, label in enumerate(layout_position_labels(self.session_review_type.get())):
            variable = tk.BooleanVar(value=label in existing)
            variable.trace_add("write", lambda *_: self._update_session_review_summary())
            self.session_cell_variables[label] = variable
            ttk.Checkbutton(self.session_cells_frame, text=label, variable=variable).grid(row=index % 10, column=index // 10, sticky="w", padx=6, pady=2)
        self.session_toml_variables = []
        for toml in self.session_review["tomls"]:
            variable = tk.BooleanVar(value=False)
            variable.trace_add("write", lambda *_: self._update_session_review_summary())
            if toml["status"] == "Suggested":
                text = f"{toml['suggested_cell_label']}: {toml['toml_filename']} (suggested)"
                ttk.Checkbutton(self.session_tomls_frame, text=text, variable=variable, wraplength=420).pack(anchor="w", padx=4, pady=2)
                self.session_toml_variables.append((variable, toml))
            else:
                ttk.Label(self.session_tomls_frame, text=f"{toml['toml_filename']}: {toml['status']}", wraplength=420).pack(anchor="w", padx=4, pady=2)
        if not self.session_review["tomls"]:
            ttk.Label(self.session_tomls_frame, text="No TOMLs found with this MP4’s filename stem.").pack(anchor="w", padx=4, pady=4)
        self._update_session_review_summary()

    def _update_session_review_summary(self) -> None:
        selected = {label for label, variable in self.session_cell_variables.items() if variable.get()}
        attachments = [toml for variable, toml in self.session_toml_variables if variable.get()]
        already_approved = {
            row["cell_label"] for row in (self.session_review or {}).get("cells", [])
            if row.get("toml_status") == "Approved"
        }
        missing = len(selected - already_approved - {toml["suggested_cell_label"] for toml in attachments})
        self.session_review_summary.set(f"Draft: {len(selected)} selected cell(s); {len(attachments)} TOML match(es) selected; {missing} selected cell(s) still lack a newly selected TOML. Nothing is saved until Approve setup.")

    def _reload_session_review(self) -> None:
        if self.session_review is None:
            return
        for item, row in self.session_video_rows.items():
            if row["video_path"] == self.session_review["video_path"]:
                self.session_video_tree.selection_set(item)
                self._open_session_video()
                return

    def _approve_session_setup(self) -> None:
        if self.session_review is None:
            messagebox.showinfo("Approve setup", "Select an MP4 first.")
            return
        cells = [label for label, variable in self.session_cell_variables.items() if variable.get()]
        attachments = [
            {"cell_label": toml["suggested_cell_label"], "toml_path": toml["toml_path"]}
            for variable, toml in self.session_toml_variables if variable.get()
        ]
        result = self._run(
            "Saving reviewed setup on Firebird…",
            lambda: self._require_service().approve_video_setup(
                video_path=self.session_review["video_path"], video_type=self.session_review_type.get(),
                cell_labels=cells, toml_attachments=attachments,
            ),
        )
        if result is not None:
            self.session_browser_status.set(f"Setup approved: {result['workflow_status']}; {result['created_targets']} new target(s), {result['imported_tomls']} TOML(s).")
            self._load_session_directory(self.session_browser_directory["path"])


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

    def _build_workspace(self) -> None:
        """Build the daily starting point without hiding evidence or actions."""

        controls = ttk.LabelFrame(self.workspace_tab, text="Find a daily session")
        controls.pack(fill="x", padx=6, pady=6)
        self.workspace_date = tk.StringVar()
        self.workspace_act = tk.StringVar()
        self.workspace_type = tk.StringVar()
        self.workspace_text = tk.StringVar()
        self.workspace_folder = tk.StringVar()
        for column, (label, variable, width) in enumerate((
            ("Day (YYYY-MM-DD)", self.workspace_date, 14),
            ("Act", self.workspace_act, 8),
            ("Type", self.workspace_type, 10),
            ("Filename text", self.workspace_text, 24),
        )):
            ttk.Label(controls, text=label).grid(row=0, column=column, padx=4, sticky="w")
            if label == "Type":
                ttk.Combobox(controls, textvariable=variable, values=("", "ba", "fight", "other", "unknown"), width=width).grid(row=1, column=column, padx=4, pady=(0, 5), sticky="ew")
            else:
                ttk.Entry(controls, textvariable=variable, width=width).grid(row=1, column=column, padx=4, pady=(0, 5), sticky="ew")
            controls.columnconfigure(column, weight=1)
        ttk.Label(controls, text="Firebird data folder").grid(
            row=2, column=0, padx=4, sticky="w"
        )
        ttk.Entry(controls, textvariable=self.workspace_folder).grid(
            row=2, column=1, columnspan=3, padx=4, pady=(0, 5), sticky="ew"
        )
        ttk.Button(
            controls,
            text="Browse Firebird folders…",
            command=self._choose_workspace_folder,
        ).grid(row=2, column=4, columnspan=2, padx=6, sticky="w")
        ttk.Button(controls, text="Find", command=self._find_workspace).grid(row=1, column=4, padx=6)
        ttk.Button(controls, text="Scan, then find", command=self._scan_then_find_workspace).grid(row=1, column=5, padx=6)
        self.workspace_summary = tk.StringVar(value="Search registered videos and reviewed discovery records. Nothing is changed by Find.")
        ttk.Label(self.workspace_tab, textvariable=self.workspace_summary, wraplength=1100).pack(anchor="w", padx=8)
        tree_frame = ttk.Frame(self.workspace_tab)
        tree_frame.pack(fill="both", expand=True, padx=6, pady=6)
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)
        self.workspace_tree = ttk.Treeview(
            tree_frame,
            columns=("status", "details", "evidence"),
            show="tree headings",
            selectmode="browse",
        )
        self.workspace_tree.heading("#0", text="Session workflow")
        self.workspace_tree.heading("status", text="Status")
        self.workspace_tree.heading("details", text="Details")
        self.workspace_tree.heading("evidence", text="Evidence")
        self.workspace_tree.column("#0", width=490, stretch=True)
        self.workspace_tree.column("status", width=150, stretch=False)
        self.workspace_tree.column("details", width=220, stretch=True)
        self.workspace_tree.column("evidence", width=400, stretch=True)
        workspace_vertical = tk.Scrollbar(
            tree_frame, orient="vertical", command=self.workspace_tree.yview,
            width=18, relief="sunken", borderwidth=1,
        )
        workspace_horizontal = tk.Scrollbar(
            tree_frame, orient="horizontal", command=self.workspace_tree.xview,
            width=18, relief="sunken", borderwidth=1,
        )
        self.workspace_tree.configure(
            yscrollcommand=workspace_vertical.set,
            xscrollcommand=workspace_horizontal.set,
        )
        self.workspace_tree.grid(row=0, column=0, sticky="nsew")
        workspace_vertical.grid(row=0, column=1, sticky="ns")
        workspace_horizontal.grid(row=1, column=0, sticky="ew")
        self.workspace_tree.bind("<<TreeviewSelect>>", lambda _: self._show_workspace_selection())
        actions = ttk.Frame(self.workspace_tab)
        actions.pack(fill="x", padx=6)
        ttk.Button(actions, text="Continue with selected video", command=self._continue_workspace_video).pack(side="left", padx=(0, 6))
        ttk.Button(
            actions,
            text="Confirm selected TOML attachment…",
            command=self._attach_workspace_toml,
        ).pack(side="left", padx=(0, 6))
        self.workspace_identity = tk.StringVar(value="Select an MP4 or any item beneath it to see the Firebird path.")
        ttk.Label(self.workspace_tab, textvariable=self.workspace_identity, wraplength=1100).pack(anchor="w", padx=8, pady=(6, 0))

    def _find_workspace(self) -> None:
        result = self._run(
            "Finding session candidates on Firebird…",
            lambda: self._require_service().find_session_workspace(
                date=self.workspace_date.get(), act=self.workspace_act.get(),
                video_type=self.workspace_type.get(), text=self.workspace_text.get(),
                search_root=self.workspace_folder.get(),
            ),
        )
        if result is None:
            return
        self.workspace_result = result
        self.workspace_rows.clear()
        self.workspace_node_candidates.clear()
        self.workspace_toml_nodes.clear()
        for item in self.workspace_tree.get_children():
            self.workspace_tree.delete(item)
        for row in result["candidates"]:
            item = self.workspace_tree.insert(
                "", "end", text=filename_for_display(row["video_path"]),
                values=(row["candidate_status"], f"Type: {row['video_type']}", row["match_evidence"]),
                open=True,
            )
            self.workspace_rows[item] = row
            self.workspace_node_candidates[item] = row
            if not row.get("video_id"):
                child = self.workspace_tree.insert(
                    item, "end", text="Register this video to begin cell review", values=("NEXT STEP", "No target exists yet", "Discovery does not register a video"),
                )
                self.workspace_node_candidates[child] = row
                continue
            targets = [
                target for target in result["targets"]
                if target["video_id"] == row["video_id"]
            ]
            attached = {
                version["tracking_target_id"]: version
                for version in result["toml_versions"]
            }
            proposals: dict[str, list[dict[str, Any]]] = {}
            for proposal in result.get("proposed_toml_matches", []):
                proposals.setdefault(proposal["tracking_target_id"], []).append(proposal)
            for target in targets:
                target_item = self.workspace_tree.insert(
                    item, "end", text=f"Cell {target['cell_label']}",
                    values=(target["target_status"], target["analysis_type"], "registered tracking target"), open=True,
                )
                self.workspace_node_candidates[target_item] = row
                version = attached.get(target["tracking_target_id"])
                if version:
                    child = self.workspace_tree.insert(
                        target_item, "end", text=filename_for_display(version["toml_registry_path"]),
                        values=("ATTACHED TOML", f"v{version['toml_version_number']}", "immutable registry copy"),
                    )
                    self.workspace_node_candidates[child] = row
                elif proposals.get(target["tracking_target_id"]):
                    for proposal in proposals[target["tracking_target_id"]]:
                        child = self.workspace_tree.insert(
                            target_item, "end", text=filename_for_display(proposal["toml_path"]),
                            values=("SUGGESTED: confirm", f"Cell {target['cell_label']}", proposal["evidence"]),
                        )
                        self.workspace_node_candidates[child] = row
                        self.workspace_toml_nodes[child] = proposal
                else:
                    child = self.workspace_tree.insert(
                        target_item, "end", text="No TOML linked or proposed", values=("NEEDS REVIEW", "", "No exact filename or TOML-content match"),
                    )
                    self.workspace_node_candidates[child] = row
        self.workspace_summary.set(
            f"{len(result['candidates'])} video candidate(s). Expand an MP4 to see each cell and its TOML status. Find is read-only.")
        self.workspace_identity.set("Select an MP4 or any item beneath it to see the Firebird path.")

    def _scan_then_find_workspace(self) -> None:
        scan = self._run("Scanning approved Firebird roots…", lambda: self._require_service().scan_and_list())
        if scan is not None:
            self._find_workspace()

    def _choose_workspace_folder(self) -> None:
        """Let an operator select only a server-approved Firebird directory."""

        dialog = tk.Toplevel(self.root)
        dialog.title("Choose Firebird data folder")
        dialog.geometry("760x500")
        current_path = tk.StringVar(value="Server-approved search folders")
        rows: dict[str, dict[str, Any]] = {}
        ttk.Label(dialog, textvariable=current_path).pack(
            anchor="w", padx=10, pady=(10, 4)
        )
        frame = ttk.Frame(dialog)
        frame.pack(fill="both", expand=True, padx=10, pady=4)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        tree = ttk.Treeview(frame, columns=("folder",), show="headings", selectmode="browse")
        tree.heading("folder", text="Firebird folder")
        tree.column("folder", width=680, stretch=True)
        vertical = tk.Scrollbar(frame, orient="vertical", command=tree.yview, width=18)
        horizontal = tk.Scrollbar(frame, orient="horizontal", command=tree.xview, width=18)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")

        loaded_path: dict[str, str | None] = {"value": None}

        def load(path: str | None) -> None:
            result = self._run(
                "Loading Firebird folders…",
                lambda: self._require_service().browse_search_folder(path),
            )
            if result is None:
                return
            rows.clear()
            for item in tree.get_children():
                tree.delete(item)
            loaded_path["value"] = result.get("path")
            current_path.set(result.get("path") or "Server-approved search folders")
            for entry in result.get("entries", []):
                item = tree.insert("", "end", values=(entry["path"],))
                rows[item] = entry

        def open_selected() -> None:
            selection = tree.selection()
            if len(selection) == 1:
                load(rows[selection[0]]["path"])

        def use_folder() -> None:
            selection = tree.selection()
            if len(selection) == 1:
                self.workspace_folder.set(rows[selection[0]]["path"])
            elif loaded_path["value"]:
                self.workspace_folder.set(loaded_path["value"])
            else:
                messagebox.showinfo("Choose Firebird folder", "Select one folder first.", parent=dialog)
                return
            dialog.destroy()

        buttons = ttk.Frame(dialog)
        buttons.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(buttons, text="Open selected", command=open_selected).pack(side="left")
        ttk.Button(buttons, text="Use selected folder", command=use_folder).pack(side="left", padx=6)
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="right")
        tree.bind("<Double-1>", lambda _: open_selected())
        load(None)

    def _show_workspace_selection(self) -> None:
        selection = self.workspace_tree.selection()
        if len(selection) != 1:
            return
        candidate = self.workspace_node_candidates[selection[0]]
        self.workspace_identity.set(
            f"MP4: {filename_for_display(candidate['video_path'])}\n"
            f"Firebird path: {candidate['video_path']}\n"
            f"Status: {candidate['candidate_status']} | Type: {candidate['video_type']} ({candidate['type_evidence']})"
        )

    def _attach_workspace_toml(self) -> None:
        selection = self.workspace_tree.selection()
        if len(selection) != 1 or selection[0] not in self.workspace_toml_nodes:
            messagebox.showinfo(
                "Confirm TOML attachment",
                "Select a TOML labelled “SUGGESTED: confirm” beneath its cell.",
            )
            return
        proposal = self.workspace_toml_nodes[selection[0]]
        if not messagebox.askyesno(
            "Confirm TOML attachment",
            "Attach this TOML to the displayed cell?\n\n"
            f"Cell: {proposal['cell_label']}\n"
            f"TOML: {filename_for_display(proposal['toml_path'])}\n"
            f"Evidence: {proposal['evidence']}\n\n"
            "Firebird will preserve an immutable registry copy; the source TOML is unchanged.",
        ):
            return
        result = self._run(
            "Attaching confirmed TOML on Firebird…",
            lambda: self._require_service().attach_toml(
                toml_path=proposal["toml_path"],
                tracking_target_id=proposal["tracking_target_id"],
            ),
        )
        if result is not None:
            self.status.set(
                "TOML attached as an immutable registry version. "
                "The source TOML was unchanged."
            )
            self._find_workspace()

    def _continue_workspace_video(self) -> None:
        selection = self.workspace_tree.selection()
        if len(selection) != 1:
            messagebox.showinfo("Find session", "Select one video candidate first.")
            return
        candidate = self.workspace_node_candidates[selection[0]]
        self._queue_video(candidate["video_path"])
        for item, row in self.intake_rows.items():
            if row["video_path"] == candidate["video_path"]:
                row["video_type"] = candidate["video_type"]
                row["video_id"] = candidate.get("video_id")
                self._update_tree_row(self.intake_tree, item, (
                    row["video_type"], "Registered" if row["video_id"] else "Not registered",
                    filename_for_display(row["video_path"]), row["video_id"] or "",
                ))
                self.intake_tree.selection_set(item)
                self.intake_tree.focus(item)
                break
        self._show_selected_video_name()
        self.notebook.select(self.intake_tab)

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
            self.discovery_tab, ("status", "video_file")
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
            self.discovery_tab, ("status", "sha256", "toml_file")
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
        ttk.Button(
            controls,
            text="Unregister selected unused video…",
            command=self._unregister_selected_video,
        ).pack(side="left", padx=6)
        ttk.Label(
            self.intake_tab,
            textvariable=self.selected_video_name,
            font=("TkDefaultFont", 12, "bold"),
        ).pack(anchor="w", padx=6, pady=(4, 0))
        self.intake_tree = self._tree(
            self.intake_tab,
            ("video_type", "status", "video_file", "video_id"),
        )
        self.intake_tree.bind(
            "<<TreeviewSelect>>", lambda _: self._show_selected_video_name()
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

    def _build_targets(self) -> None:
        self.target_identity = tk.StringVar(
            value="Generate a verified still before selecting cells."
        )
        ttk.Label(
            self.targets_tab,
            textvariable=self.target_identity,
            wraplength=1100,
        ).pack(anchor="w", padx=6, pady=6)
        body = ttk.PanedWindow(self.targets_tab, orient="horizontal")
        body.pack(fill="both", expand=True)
        image_panel = ttk.Frame(body)
        controls_panel = ttk.Frame(body)
        body.add(image_panel, weight=3)
        body.add(controls_panel, weight=2)
        self.target_image_label = ttk.Label(
            image_panel, text="No verified still loaded."
        )
        self.target_image_label.pack(fill="both", expand=True, padx=6, pady=6)

        layout_controls = ttk.Frame(controls_panel)
        layout_controls.pack(fill="x", padx=6, pady=4)
        ttk.Label(layout_controls, text="Layout").pack(side="left")
        self.target_layout = tk.StringVar(value="unknown")
        ttk.Combobox(
            layout_controls,
            textvariable=self.target_layout,
            values=("ba", "fight", "other", "unknown"),
            state="readonly",
            width=10,
        ).pack(side="left", padx=5)
        ttk.Button(
            layout_controls,
            text="Load positions",
            command=self._load_layout_positions,
        ).pack(side="left")
        ttk.Button(
            layout_controls,
            text="Check all",
            command=lambda: self._set_all_positions(True),
        ).pack(side="left", padx=(10, 0))
        ttk.Button(
            layout_controls,
            text="Uncheck all",
            command=lambda: self._set_all_positions(False),
        ).pack(side="left", padx=(4, 0))
        ttk.Label(layout_controls, text="Analysis type").pack(
            side="left", padx=(14, 0)
        )
        self.target_analysis = tk.StringVar(value="unknown")
        ttk.Combobox(
            layout_controls,
            textvariable=self.target_analysis,
            values=("ba", "fight", "other", "unknown"),
            state="readonly",
            width=10,
        ).pack(side="left", padx=5)

        ttk.Label(
            controls_panel,
            text=(
                "Check the occupied, lab-defined cell labels. Use Other or "
                "unknown for a manual label list."
            ),
            wraplength=440,
        ).pack(anchor="w", padx=6)
        self.position_frame = ttk.LabelFrame(
            controls_panel, text="Preset positions"
        )
        self.position_frame.pack(fill="x", padx=6, pady=5)
        self.manual_frame = ttk.LabelFrame(
            controls_panel, text="Other/unknown cell labels"
        )
        self.manual_frame.pack(fill="x", padx=6, pady=5)
        ttk.Label(
            self.manual_frame,
            text="One label per line or comma-separated:",
        ).pack(anchor="w", padx=4)
        self.manual_labels = tk.Text(
            self.manual_frame, width=35, height=4
        )
        self.manual_labels.pack(fill="x", padx=4, pady=4)

        action_row = ttk.Frame(controls_panel)
        action_row.pack(fill="x", padx=6, pady=4)
        ttk.Button(
            action_row,
            text="Refresh existing targets",
            command=self._refresh_targets,
        ).pack(side="left")
        ttk.Button(
            action_row,
            text="Create selected targets on Firebird",
            command=self._create_targets,
        ).pack(side="left", padx=5)
        ttk.Button(
            action_row,
            text="Remove selected targets…",
            command=self._void_selected_target,
        ).pack(side="left", padx=5)
        self.show_voided_targets = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            action_row,
            text="Show removed",
            variable=self.show_voided_targets,
            command=self._refresh_targets,
        ).pack(side="left", padx=5)
        ttk.Button(
            action_row,
            text="Restore selected",
            command=self._restore_selected_target,
        ).pack(side="left", padx=5)
        ttk.Button(
            action_row,
            text="Export latest CSV",
            command=self._export_targets,
        ).pack(side="left")
        self.target_result = tk.StringVar()
        ttk.Label(
            controls_panel,
            textvariable=self.target_result,
            wraplength=440,
        ).pack(anchor="w", padx=6)
        ttk.Label(
            controls_panel, text="Existing targets for this video"
        ).pack(anchor="w", padx=6, pady=(6, 0))
        self.existing_targets_tree = self._tree(
            controls_panel,
            ("cell_label", "analysis_type", "status", "target_id"),
            selectmode="extended",
        )
        self.existing_targets_tree.configure(
            height=10,
            displaycolumns=("cell_label", "analysis_type", "status"),
        )
        self.existing_targets_tree.column("cell_label", width=80, stretch=False)
        self.existing_targets_tree.column("analysis_type", width=100, stretch=False)
        self.existing_targets_tree.column("status", width=180, stretch=True)
        self._load_layout_positions()

    def _build_tomls(self) -> None:
        controls = ttk.Frame(self.toml_tab)
        controls.pack(fill="x", padx=6, pady=5)
        ttk.Button(
            controls, text="Upload TOML files…", command=self._upload_toml_files
        ).pack(side="left")
        ttk.Button(
            controls, text="Upload TOML folder…", command=self._upload_toml_folder
        ).pack(side="left", padx=5)
        ttk.Button(
            controls,
            text="Refresh remote TOML queue",
            command=self._refresh_remote_tomls,
        ).pack(side="left")
        ttk.Button(
            controls, text="Inspect selected", command=self._inspect_selected_toml
        ).pack(side="left", padx=5)
        ttk.Label(
            self.toml_tab,
            text=(
                "Sources awaiting explicit attachment. Uploads are "
                "hash-verified; raw sources are not modified."
            ),
        ).pack(anchor="w", padx=6)
        self.toml_source_tree = self._tree(
            self.toml_tab,
            ("source", "sha256", "top_evidence", "toml_file"),
            selectmode="browse",
        )
        self.toml_source_tree.bind(
            "<<TreeviewSelect>>", lambda _: self._toml_source_changed()
        )

        lower = ttk.PanedWindow(self.toml_tab, orient="horizontal")
        lower.pack(fill="both", expand=True, padx=6, pady=4)
        suggestions_panel = ttk.LabelFrame(
            lower, text="Ranked match suggestions"
        )
        targets_panel = ttk.LabelFrame(
            lower, text="All targets for manual attachment"
        )
        lower.add(suggestions_panel, weight=1)
        lower.add(targets_panel, weight=1)
        self.toml_suggestion_tree = self._tree(
            suggestions_panel,
            ("confidence", "cell", "analysis", "video", "target_id"),
            selectmode="browse",
        )
        ttk.Button(
            suggestions_panel,
            text="Attach to selected suggestion…",
            command=lambda: self._attach_selected_toml(manual=False),
        ).pack(anchor="w", padx=6, pady=(0, 5))
        self.toml_target_tree = self._tree(
            targets_panel,
            ("cell", "analysis", "video", "target_id"),
            selectmode="browse",
        )
        ttk.Button(
            targets_panel,
            text="Manually attach to selected target…",
            command=lambda: self._attach_selected_toml(manual=True),
        ).pack(anchor="w", padx=6, pady=(0, 5))
        self.toml_result = tk.StringVar(
            value="Select and inspect a TOML. No automatic attachment occurs."
        )
        ttk.Label(
            self.toml_tab,
            textvariable=self.toml_result,
            wraplength=1100,
        ).pack(anchor="w", padx=6, pady=4)

    def _build_legacy_review(self) -> None:
        controls = ttk.Frame(self.legacy_tab)
        controls.pack(fill="x", padx=6, pady=5)
        ttk.Button(
            controls,
            text="Scan approved existing-data roots…",
            command=self._scan_existing_data,
        ).pack(side="left")
        ttk.Button(
            controls,
            text="Refresh review records",
            command=self._refresh_legacy_reviews,
        ).pack(side="left", padx=5)
        ttk.Button(
            controls,
            text="Export review CSVs",
            command=self._export_legacy_reports,
        ).pack(side="left")
        ttk.Label(
            self.legacy_tab,
            text=(
                "Sources are read-only. Exact metadata may create DRAFT "
                "targets; uncertain identity, orphans, and duplicates remain "
                "for human review. This stage never launches IDtracker."
            ),
            wraplength=1100,
        ).pack(anchor="w", padx=6)

        review_notebook = ttk.Notebook(self.legacy_tab)
        review_notebook.pack(fill="both", expand=True, padx=6, pady=5)
        toml_panel = ttk.Frame(review_notebook)
        orphan_panel = ttk.Frame(review_notebook)
        duplicate_panel = ttk.Frame(review_notebook)
        review_notebook.add(toml_panel, text="TOML identity")
        review_notebook.add(orphan_panel, text="Session identity")
        review_notebook.add(duplicate_panel, text="Possible duplicates")
        self.legacy_toml_tree = self._tree(
            toml_panel,
            (
                "status",
                "evidence",
                "cell",
                "analysis",
                "target_id",
                "toml_file",
            ),
            selectmode="browse",
        )
        self.legacy_orphan_tree = self._tree(
            orphan_panel,
            ("status", "reason", "target_id", "session_folder"),
            selectmode="browse",
        )
        self.legacy_duplicate_tree = self._tree(
            duplicate_panel,
            ("evidence", "value", "count", "paths"),
            selectmode="browse",
        )
        self.legacy_result = tk.StringVar(
            value="No existing-data review has been loaded."
        )
        ttk.Label(
            self.legacy_tab,
            textvariable=self.legacy_result,
            wraplength=1100,
        ).pack(anchor="w", padx=6, pady=(0, 5))

    def _load_layout_positions(self) -> None:
        for child in self.position_frame.winfo_children():
            child.destroy()
        self.position_variables.clear()
        layout = self.target_layout.get()
        labels = layout_position_labels(layout)
        count = layout_position_count(layout)
        self.target_analysis.set(layout)
        if count == 0:
            ttk.Label(
                self.position_frame,
                text="Use the explicit manual-label field below.",
            ).grid(row=0, column=0, padx=4, pady=4)
            return
        for index in range(count):
            selected = tk.BooleanVar(value=False)
            label = tk.StringVar(value=labels[index])
            self.position_variables.append((selected, label))
            group_column = 0 if index < (count + 1) // 2 else 3
            row = index if group_column == 0 else index - (count + 1) // 2
            ttk.Checkbutton(
                self.position_frame,
                text=labels[index],
                variable=selected,
            ).grid(row=row, column=group_column, sticky="w", padx=3, pady=1)
            ttk.Entry(
                self.position_frame, textvariable=label, width=10
            ).grid(row=row, column=group_column + 1, padx=(0, 8), pady=1)

    def _set_all_positions(self, selected: bool) -> None:
        """Select or clear every visible authoritative position."""

        for variable, _ in self.position_variables:
            variable.set(selected)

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
            self._refresh_session_browser()

    def _browse(self, remote_path: str | None) -> None:
        result = self._run(
            "Loading server-approved directory…",
            lambda: self._require_service().browse(remote_path),
        )
        if result is None:
            return
        self._clear_tree(self.browser_tree)
        self.browser_rows.clear()
        self.browser_path.set(result.get("path") or "Server-approved roots")
        for entry in result.get("entries", []):
            item = self._insert_tree_row(
                self.browser_tree,
                (entry["name"], entry["kind"], entry["path"]),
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
        item = self._insert_tree_row(
            self.intake_tree,
            ("unknown", "Not registered", filename_for_display(path), ""),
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
        self._clear_tree(self.video_discovery_tree)
        self.discovery_rows.clear()
        for row in result["videos"]:
            item = self._insert_tree_row(
                self.video_discovery_tree,
                (
                    row["discovery_status"],
                    filename_for_display(row["canonical_path"]),
                ),
            )
            self.discovery_rows[item] = row
        self._clear_tree(self.toml_discovery_tree)
        for row in result["tomls"]:
            item = self._insert_tree_row(
                self.toml_discovery_tree,
                (
                    row["discovery_status"],
                    row.get("content_hash") or "",
                    filename_for_display(row["canonical_path"]),
                ),
            )
            self.discovery_rows[item] = row

    def _add_discovered(self) -> None:
        for item in self.video_discovery_tree.selection():
            self._queue_video(self.discovery_rows[item]["canonical_path"])
        self.notebook.select(self.intake_tab)

    def _set_type(self) -> None:
        for item in self.intake_tree.selection():
            row = self.intake_rows[item]
            row["video_type"] = self.assigned_type.get()
            values = list(self.intake_tree.item(item, "values"))
            values[0] = row["video_type"]
            self._update_tree_row(self.intake_tree, item, tuple(values))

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

    def _unregister_selected_video(self) -> None:
        try:
            video = self._selected_registered_video()
        except ValueError as error:
            messagebox.showerror("Unregister video", str(error))
            return
        reason = simpledialog.askstring(
            "Unregister unused video",
            "Why should this MP4 return to the discovery queue?\n\n"
            "The raw MP4 remains on Firebird. This is blocked if it has targets.",
            parent=self.root,
        )
        if reason is None:
            return
        if not reason.strip():
            messagebox.showerror("Unregister video", "A reason is required.")
            return
        if not messagebox.askyesno(
            "Unregister unused video",
            f"Return this video to the discovery queue?\n\n"
            f"{filename_for_display(video['video_path'])}\n\n"
            "The raw MP4 will not be changed.",
        ):
            return
        result = self._run(
            "Unregistering unused video on Firebird…",
            lambda: self._require_service().unregister_video(
                video["video_id"], reason=reason
            ),
        )
        if result is None:
            return
        selected_item = self.intake_tree.selection()[0]
        self.intake_rows[selected_item]["video_id"] = None
        self._update_tree_row(
            self.intake_tree,
            selected_item,
            (
                video["video_type"], "Not registered",
                filename_for_display(video["video_path"]), "",
            ),
        )
        self.status.set("Video returned to discovery. Raw Firebird MP4 was untouched.")

    def _apply_registration_results(
        self, selected: list[str], results: list[dict[str, Any]]
    ) -> None:
        for item, result in zip(selected, results):
            self.intake_rows[item]["video_id"] = result["video_id"]
            self._update_tree_row(
                self.intake_tree,
                item,
                (
                    result["video_type"],
                    "Registered",
                    filename_for_display(result["video_path"]),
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

    def _show_selected_video_name(self) -> None:
        """Keep the active video obvious without crowding the table."""

        selection = self.intake_tree.selection()
        if len(selection) != 1:
            self.selected_video_name.set("Selected video: choose one row.")
            return
        path = self.intake_rows[selection[0]]["video_path"]
        self.selected_video_name.set(
            f"Selected video: {filename_for_display(path)}"
        )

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
        self.current_preview = result
        self.image_label.configure(image=image, text="")
        self.target_image_label.configure(image=image, text="")
        self.authoritative_path.set(
            f"Video: {filename_for_display(result.video_path)}\n"
            f"Firebird path: {result.video_path}\n"
            f"Firebird still: {filename_for_display(result.remote_still_path)}\n"
            f"SHA-256: {result.still_sha256} | frame {result.frame_number}\n"
            f"Disposable Mac copy: {result.local_cache_path}"
        )
        self.notebook.select(self.preview_tab)
        self.status.set("Verified still downloaded and displayed.")
        selected_video = self._selected_registered_video()
        self.target_layout.set(selected_video["video_type"])
        self.target_analysis.set(selected_video["video_type"])
        self._load_layout_positions()
        self.target_identity.set(
            f"Video: {filename_for_display(result.video_path)}\n"
            f"Firebird path: {result.video_path}\n"
            f"Firebird still: {filename_for_display(result.remote_still_path)}\n"
            f"Verified SHA-256: {result.still_sha256}"
        )
        self._refresh_targets()

    def _clear_cache(self) -> None:
        removed = self._run(
            "Clearing disposable cache…",
            lambda: self._require_service().cache.clear(),
        )
        if removed is not None:
            self.preview_image = None
            self.current_preview_video_id = None
            self.current_preview = None
            self.image_label.configure(
                image="", text="No verified still downloaded."
            )
            self.target_image_label.configure(
                image="", text="No verified still loaded."
            )
            self.target_identity.set(
                "Generate a verified still before selecting cells."
            )
            self.status.set(
                f"Removed {removed} cached file(s). Firebird was untouched."
            )

    def _require_preview(self) -> StillPreview:
        if self.current_preview is None:
            raise ValueError(
                "Generate and display a verified still before selecting cells."
            )
        self.current_preview.verify_local_cache()
        return self.current_preview

    def _refresh_targets(self) -> None:
        result = self._run(
            "Loading existing targets from Firebird…",
            lambda: self._require_service().list_targets(
                self._require_preview().video_id,
                include_voided=self.show_voided_targets.get(),
            ),
        )
        if result is None:
            return
        self._clear_tree(self.existing_targets_tree)
        self.active_target_labels = {
            target["cell_label"]
            for target in result
            if target["target_status"] != "VOIDED"
        }
        for target in result:
            self._insert_tree_row(
                self.existing_targets_tree,
                (
                    target["cell_label"],
                    target["analysis_type"],
                    target["target_status"],
                    target["tracking_target_id"],
                ),
            )
        self.target_result.set(
            f"{len(result)} target(s) for this Firebird video."
        )

    def _selected_target_ids(self) -> list[str]:
        selection = self.existing_targets_tree.selection()
        if not selection:
            raise ValueError("Select one or more targets first.")
        return [
            str(self.existing_targets_tree.item(item, "values")[3])
            for item in selection
        ]

    def _void_selected_target(self) -> None:
        try:
            target_ids = self._selected_target_ids()
        except ValueError as error:
            messagebox.showerror("Remove target", str(error))
            return
        reason = simpledialog.askstring(
            "Remove selected target",
            "Why should this cell be removed from active work?\n\n"
            "This records an audited VOIDED status; it does not delete history.",
            parent=self.root,
        )
        if reason is None:
            return
        if not reason.strip():
            messagebox.showerror("Remove target", "A reason is required.")
            return
        result = self._run(
            "Removing target from active work on Firebird…",
            lambda: self._require_service().void_targets(
                target_ids, reason=reason
            ),
        )
        if result is not None:
            self.target_result.set(
                f"Removed {len(result['voided'])} target(s) from active work. "
                "Use Show removed to inspect or restore them."
            )
            self._refresh_targets()

    def _restore_selected_target(self) -> None:
        try:
            target_ids = self._selected_target_ids()
        except ValueError as error:
            messagebox.showerror("Restore target", str(error))
            return
        reason = simpledialog.askstring(
            "Restore selected target", "Why should this target be restored?",
            parent=self.root,
        )
        if reason is None:
            return
        if not reason.strip():
            messagebox.showerror("Restore target", "A reason is required.")
            return
        result = self._run(
            "Restoring target on Firebird…",
            lambda: self._require_service().restore_targets(
                target_ids, reason=reason
            ),
        )
        if result is not None:
            self.target_result.set(f"Restored {len(result['restored'])} target(s).")
            self._refresh_targets()

    def _target_labels(self) -> list[str]:
        layout = self.target_layout.get()
        if layout in {"ba", "fight"}:
            return selected_position_labels(
                [
                    (selected.get(), label.get())
                    for selected, label in self.position_variables
                ]
            )
        raw = self.manual_labels.get("1.0", "end")
        values = [
            value.strip().upper()
            for line in raw.splitlines()
            for value in line.split(",")
            if value.strip()
        ]
        if not values:
            raise ValueError("enter at least one occupied cell label")
        if len(values) != len(set(values)):
            raise ValueError("occupied cell labels contain duplicates")
        return values

    def _create_targets(self) -> None:
        try:
            preview = self._require_preview()
            labels = self._target_labels()
        except ValueError as error:
            messagebox.showerror("Occupied cells", str(error))
            return
        already_created = sorted(set(labels) & self.active_target_labels)
        if already_created:
            messagebox.showinfo(
                "Targets already exist",
                "No targets were created. Uncheck these existing cell(s) and "
                "create only the remaining cells:\n\n"
                + ", ".join(already_created),
            )
            return
        if not messagebox.askyesno(
            "Create tracking targets",
            "Create these targets on Firebird?\n\n"
            f"Video: {filename_for_display(preview.video_path)}\n"
            f"Firebird path: {preview.video_path}\n"
            f"Analysis: {self.target_analysis.get()}\n"
            f"Cells: {', '.join(labels)}",
        ):
            return
        result = self._run(
            "Creating duplicate-safe targets on Firebird…",
            lambda: self._require_service().create_targets(
                video_id=preview.video_id,
                cell_labels=labels,
                analysis_type=self.target_analysis.get(),
            ),
        )
        if result is None:
            return
        self.target_result.set(
            f"Created {len(result['created'])}; already existed "
            f"{len(result['existing'])}. Latest CSV: "
            f"{result['export_path']}"
        )
        self._refresh_targets()

    def _export_targets(self) -> None:
        result = self._run(
            "Exporting latest tracking targets on Firebird…",
            lambda: self._require_service().export_targets(),
        )
        if result is not None:
            self.target_result.set(
                f"Firebird export: {result['output_path']}\n"
                f"SHA-256: {result['output_hash']}"
            )

    def _add_toml_inspection(
        self, inspection: dict[str, Any], *, source_kind: str
    ) -> None:
        top = (
            inspection["suggestions"][0]["match_confidence"]
            if inspection["suggestions"]
            else "MANUAL_REVIEW"
        )
        item = self._insert_tree_row(
            self.toml_source_tree,
            (
                source_kind,
                inspection["toml_hash"],
                top,
                filename_for_display(inspection["toml_path"]),
            ),
        )
        self.toml_sources[item] = inspection

    def _upload_paths(self, paths: list[Path]) -> None:
        if not paths:
            return
        try:
            service = self._require_service()
        except RuntimeError as error:
            messagebox.showerror("TOML upload", str(error))
            return
        successes = 0
        failures: list[str] = []
        for path in paths:
            self.status.set(f"Uploading and verifying {path.name}…")
            self.root.update_idletasks()
            try:
                inspection = service.upload_local_toml(path)
            except Exception as error:
                failures.append(f"{path.name}: {error}")
                continue
            self._add_toml_inspection(
                inspection, source_kind="Mac SSH upload"
            )
            successes += 1
        self.toml_result.set(
            f"Uploaded and verified {successes} TOML(s); "
            f"{len(failures)} failed."
        )
        if failures:
            messagebox.showerror(
                "Some TOMLs were not uploaded", "\n".join(failures)
            )

    def _upload_toml_files(self) -> None:
        filenames = filedialog.askopenfilenames(
            title="Select TOML files",
            filetypes=(("TOML files", "*.toml"),),
        )
        self._upload_paths([Path(filename) for filename in filenames])

    def _upload_toml_folder(self) -> None:
        directory = filedialog.askdirectory(title="Select TOML folder")
        if not directory:
            return
        try:
            paths = find_local_tomls(directory)
        except ValueError as error:
            messagebox.showerror("TOML folder", str(error))
            return
        if not paths:
            messagebox.showinfo(
                "TOML folder", "No visible regular .toml files were found."
            )
            return
        self._upload_paths(paths)

    def _refresh_remote_tomls(self) -> None:
        result = self._run(
            "Loading unattached Firebird TOMLs…",
            lambda: self._require_service().list_discovery_queues(),
        )
        if result is None:
            return
        for item in list(self.toml_sources):
            values = self.toml_source_tree.item(item, "values")
            if values and values[0] == "Firebird discovery":
                self._remove_tree_row(self.toml_source_tree, item)
                del self.toml_sources[item]
        for row in result["tomls"]:
            inspection = {
                "toml_path": row["canonical_path"],
                "toml_hash": row.get("content_hash") or "",
                "suggestions": [],
            }
            self._add_toml_inspection(
                inspection, source_kind="Firebird discovery"
            )
        self.toml_result.set(
            f"{len(result['tomls'])} unattached Firebird TOML(s). "
            "Select one and inspect it."
        )

    def _selected_toml_source(self) -> tuple[str, dict[str, Any]]:
        selection = self.toml_source_tree.selection()
        if len(selection) != 1:
            raise ValueError("select one TOML source")
        return selection[0], self.toml_sources[selection[0]]

    def _toml_source_changed(self) -> None:
        self.current_toml_inspection = None
        self._clear_tree(self.toml_suggestion_tree)
        self._clear_tree(self.toml_target_tree)
        self.toml_result.set(
            "Selection changed. Inspect this TOML before attaching it."
        )

    def _inspect_selected_toml(self) -> None:
        try:
            item, source = self._selected_toml_source()
        except ValueError as error:
            messagebox.showerror("TOML inspection", str(error))
            return
        inspection = self._run(
            "Inspecting TOML evidence on Firebird…",
            lambda: self._require_service().inspect_remote_toml(
                source["toml_path"]
            ),
        )
        if inspection is None:
            return
        self.toml_sources[item] = inspection
        self._update_tree_row(
            self.toml_source_tree,
            item,
            (
                self.toml_source_tree.item(item, "values")[0],
                inspection["toml_hash"],
                (
                    inspection["suggestions"][0]["match_confidence"]
                    if inspection["suggestions"]
                    else "MANUAL_REVIEW"
                ),
                filename_for_display(inspection["toml_path"]),
            ),
        )
        self.current_toml_inspection = inspection
        self._clear_tree(self.toml_suggestion_tree)
        for suggestion in inspection["suggestions"]:
            self._insert_tree_row(
                self.toml_suggestion_tree,
                (
                    suggestion["match_confidence"],
                    suggestion["cell_label"],
                    suggestion["analysis_type"],
                    suggestion["video_filename"],
                    suggestion["tracking_target_id"],
                ),
            )
        targets = self._run(
            "Loading targets for manual attachment…",
            lambda: self._require_service().list_all_targets(),
        )
        if targets is None:
            return
        self._clear_tree(self.toml_target_tree)
        for target in targets:
            self._insert_tree_row(
                self.toml_target_tree,
                (
                    target["cell_label"],
                    target["analysis_type"],
                    target["video_filename"],
                    target["tracking_target_id"],
                ),
            )
        self.toml_result.set(
            f"Inspection found {len(inspection['suggestions'])} suggestion(s). "
            "Select and explicitly confirm one, or select a manual target."
        )

    def _attach_selected_toml(self, *, manual: bool) -> None:
        if self.current_toml_inspection is None:
            messagebox.showerror("TOML attachment", "Inspect a TOML first.")
            return
        tree = self.toml_target_tree if manual else self.toml_suggestion_tree
        selection = tree.selection()
        if len(selection) != 1:
            messagebox.showerror(
                "TOML attachment",
                "Select one target from the appropriate list.",
            )
            return
        values = tree.item(selection[0], "values")
        target_id = str(values[-1])
        evidence = "manual selection" if manual else str(values[0])
        if not messagebox.askyesno(
            "Attach TOML version",
            "Create a new TOML version on Firebird?\n\n"
            f"Source: {self.current_toml_inspection['toml_path']}\n"
            f"SHA-256: {self.current_toml_inspection['toml_hash']}\n"
            f"Target: {target_id}\n"
            f"Selection: {evidence}",
        ):
            return
        result = self._run(
            "Copying and attaching TOML on Firebird…",
            lambda: self._require_service().attach_toml(
                toml_path=self.current_toml_inspection["toml_path"],
                tracking_target_id=target_id,
            ),
        )
        if result is None:
            return
        version = result["toml_version"]
        source_selection = self.toml_source_tree.selection()
        if len(source_selection) == 1:
            source_item = source_selection[0]
            self._remove_tree_row(self.toml_source_tree, source_item)
            self.toml_sources.pop(source_item, None)
        self.current_toml_inspection = None
        self._clear_tree(self.toml_suggestion_tree)
        self._clear_tree(self.toml_target_tree)
        self._refresh_remote_tomls()
        self.toml_result.set(
            f"{result['status']}: TOML v{version['toml_version_number']} "
            f"for {target_id}\nRegistry copy: "
            f"{version['toml_registry_path']}"
        )

    def _scan_existing_data(self) -> None:
        if not messagebox.askyesno(
            "Scan existing Firebird data",
            "Recursively inventory only the administrator-approved legacy "
            "roots?\n\nDiscovered source files will not be changed. The "
            "registry will receive inventory/review records, and only exact "
            "video + cell + analysis metadata may create DRAFT targets.",
        ):
            return
        result = self._run(
            "Scanning approved existing-data roots on Firebird…",
            lambda: self._require_service().scan_existing_data(),
        )
        if result is None:
            return
        self._refresh_legacy_reviews()
        self.legacy_result.set(
            f"Scan complete: {result['files_seen']} recognized files; "
            f"{result['toml_reviews']} TOML reviews; "
            f"{result['orphan_sessions']} unresolved sessions; "
            f"{result['duplicate_candidates']} possible duplicate groups; "
            f"{result['issue_count']} issue(s)."
        )

    def _refresh_legacy_reviews(self) -> None:
        result = self._run(
            "Loading existing-data review records…",
            lambda: self._require_service().list_legacy_reviews(),
        )
        if result is None:
            return
        self._clear_tree(self.legacy_toml_tree)
        for row in result["toml_identity_reviews"]:
            self._insert_tree_row(
                self.legacy_toml_tree,
                (
                    row["review_status"],
                    row["evidence_level"],
                    row.get("suggested_cell_label") or "",
                    row.get("suggested_analysis_type") or "",
                    row.get("suggested_tracking_target_id") or "",
                    filename_for_display(row["toml_path"]),
                ),
            )
        self._clear_tree(self.legacy_orphan_tree)
        for row in result["orphan_sessions"]:
            self._insert_tree_row(
                self.legacy_orphan_tree,
                (
                    row["review_status"],
                    row["orphan_reason"],
                    row.get("suggested_tracking_target_id") or "",
                    filename_for_display(row["session_path"]),
                ),
            )
        self._clear_tree(self.legacy_duplicate_tree)
        for row in result["duplicate_candidates"]:
            self._insert_tree_row(
                self.legacy_duplicate_tree,
                (
                    row["evidence_kind"],
                    row["evidence_value"],
                    row["candidate_count"],
                    row["paths_json"],
                ),
            )
        self.legacy_result.set(
            f"Loaded {len(result['toml_identity_reviews'])} TOML review(s), "
            f"{len(result['orphan_sessions'])} session record(s), and "
            f"{len(result['duplicate_candidates'])} duplicate candidate(s)."
        )

    def _export_legacy_reports(self) -> None:
        result = self._run(
            "Exporting existing-data review CSVs on Firebird…",
            lambda: self._require_service().export_legacy_review_reports(),
        )
        if result is None:
            return
        reports = result["reports"]
        summary = "; ".join(
            f"{name}: {report['row_count']} row(s) at {report['path']}"
            for name, report in sorted(reports.items())
        )
        self.legacy_result.set(summary)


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
