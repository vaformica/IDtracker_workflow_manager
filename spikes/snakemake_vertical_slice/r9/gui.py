#!/usr/bin/env python3
"""Focused R9 Mac GUI for Firebird discovery and video setup review."""

from __future__ import annotations

from pathlib import Path
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

from idtracker_workflow_manager.mac_client import (
    ConnectionProfile,
    RemoteIntakeService,
    StillPreview,
    layout_position_labels,
)


TEST_ROOT = "/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing"
DEFAULT_PROFILE = ConnectionProfile(
    host="firebird",
    user="vformic1-swat",
    remote_command=f"{TEST_ROOT}/backend/venv/bin/idtracker-firebird-backend",
    remote_config_path=f"{TEST_ROOT}/backend/config/backend.json",
)
DEFAULT_CACHE = (
    Path.home()
    / "Library"
    / "Caches"
    / "IDtrackerWorkflowManager"
    / "r9-stills"
)
VIDEO_FILTERS = (
    "All videos",
    "Needs cell review",
    "Needs TOMLs",
    "Ready for IDtracker",
)
ZOOM_LEVELS = (0.25, 0.5, 1.0, 2.0, 3.0, 4.0)


def missing_toml_count(row: dict[str, Any]) -> int:
    return max(0, int(row.get("selected_cells", 0)) - int(row.get("approved_tomls", 0)))


def row_matches(row: dict[str, Any], query: str, selected_filter: str) -> bool:
    words = query.casefold().split()
    text = " ".join(
        str(row.get(key, ""))
        for key in ("video_filename", "session", "video_type", "state", "next_action")
    ).casefold()
    if not all(word in text for word in words):
        return False
    if selected_filter == "All videos":
        return True
    if selected_filter == "Needs cell review":
        return row.get("state") == "Needs cell review"
    if selected_filter == "Needs TOMLs":
        return missing_toml_count(row) > 0
    if selected_filter == "Ready for IDtracker":
        return row.get("state") == "Ready for IDtracker"
    return True


def suggested_attachments(
    tomls: list[dict[str, Any]], selected_paths: set[str], selected_cells: set[str]
) -> list[dict[str, str]]:
    attachments = []
    seen_cells: set[str] = set()
    for toml in tomls:
        cell = (toml.get("suggested_cell_label") or "").upper()
        if toml["toml_path"] not in selected_paths or cell not in selected_cells:
            continue
        if cell in seen_cells:
            raise ValueError(f"More than one TOML was selected for cell {cell}.")
        seen_cells.add(cell)
        attachments.append({"cell_label": cell, "toml_path": toml["toml_path"]})
    return attachments


def scan_summary(result: dict[str, Any]) -> str:
    scan = result["scan"]
    videos = result["videos"]
    tomls = result["tomls"]
    statuses: dict[str, int] = {}
    for item in [*videos, *tomls]:
        status = str(item.get("discovery_status", "UNKNOWN"))
        statuses[status] = statuses.get(status, 0) + 1
    status_text = ", ".join(
        f"{count} {name.lower().replace('_', ' ')}"
        for name, count in sorted(statuses.items())
    ) or "no inventory records"
    return (
        f"Scan {scan['scan_id']}: {scan.get('discovered_count', 0)} newly stable, "
        f"{scan.get('changed_count', 0)} changed, {scan.get('unstable_count', 0)} too new/partial, "
        f"and {scan.get('issue_count', 0)} issue(s). Pending review queue: "
        f"{len(videos)} video record(s), {len(tomls)} TOML record(s); {status_text}. "
        "No video, cell, or TOML was approved automatically."
    )


def sorted_tomls(
    rows: list[dict[str, Any]], column: str, reverse: bool
) -> list[dict[str, Any]]:
    keys = {
        "cell": "suggested_cell_label",
        "status": "status",
        "file": "toml_filename",
        "evidence": "evidence",
    }
    key = keys[column]
    return sorted(
        rows,
        key=lambda row: str(row.get(key) or "").casefold(),
        reverse=reverse,
    )


def zoomed_photo(image: tk.PhotoImage, factor: float) -> tk.PhotoImage:
    if factor < 1:
        divisor = round(1 / factor)
        return image.subsample(divisor, divisor)
    if factor > 1:
        multiplier = round(factor)
        return image.zoom(multiplier, multiplier)
    return image


class R9App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("IDtracker Workflow — Find and prepare videos")
        self.root.geometry("1350x850")
        self.root.minsize(980, 650)
        self.service = RemoteIntakeService.from_profile(
            DEFAULT_PROFILE, cache_directory=DEFAULT_CACHE
        )
        self.all_rows: list[dict[str, Any]] = []
        self.visible_rows: dict[str, dict[str, Any]] = {}
        self.review: dict[str, Any] | None = None
        self.review_video_path: str | None = None
        self.cell_variables: dict[str, tk.BooleanVar] = {}
        self.toml_rows: dict[str, dict[str, Any]] = {}
        self.full_image: tk.PhotoImage | None = None
        self.preview_image: tk.PhotoImage | None = None
        self.busy = False
        self.sort_column = "video_filename"
        self.sort_reverse = False
        self.toml_sort_column = "cell"
        self.toml_sort_reverse = False
        self.log_lines: list[str] = []
        self._build()
        self.root.after(150, self.refresh_queue)

    def _build(self) -> None:
        style = ttk.Style(self.root)
        style.configure("Treeview", rowheight=27)
        style.configure("R9.Vertical.TScrollbar", width=23, arrowsize=22)
        style.configure("R9.Horizontal.TScrollbar", width=23, arrowsize=22)

        heading = ttk.Frame(self.root)
        heading.pack(fill="x", padx=10, pady=10)
        ttk.Label(
            heading, text="1. Find a video  →  2. Confirm cells and TOMLs  →  3. Save setup",
            font=("", 15, "bold"),
        ).pack(side="left")
        self.scan_button = ttk.Button(
            heading, text="Scan central folders", command=self.scan_folders
        )
        self.scan_button.pack(side="right")
        ttk.Button(heading, text="Diagnostics…", command=self.show_diagnostics).pack(
            side="right", padx=8
        )
        self.refresh_button = ttk.Button(
            heading, text="Refresh list", command=self.refresh_queue
        )
        self.refresh_button.pack(side="right", padx=8)

        filters = ttk.Frame(self.root)
        filters.pack(fill="x", padx=10, pady=(0, 8))
        ttk.Label(filters, text="Find filename, date, or type:").pack(side="left")
        self.query = tk.StringVar()
        ttk.Entry(filters, textvariable=self.query, width=34).pack(
            side="left", padx=(6, 14)
        )
        self.query.trace_add("write", lambda *_args: self.render_queue())
        ttk.Label(filters, text="Show:").pack(side="left")
        self.video_filter = tk.StringVar(value=VIDEO_FILTERS[0])
        picker = ttk.Combobox(
            filters, textvariable=self.video_filter, values=VIDEO_FILTERS,
            state="readonly", width=23,
        )
        picker.pack(side="left", padx=6)
        picker.bind("<<ComboboxSelected>>", lambda _event: self.render_queue())

        panes = ttk.Panedwindow(self.root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        queue_panel = ttk.LabelFrame(panes, text="Videos in the central Firebird folders")
        review_panel = ttk.LabelFrame(panes, text="Selected video setup")
        panes.add(queue_panel, weight=3)
        panes.add(review_panel, weight=4)
        self._build_queue(queue_panel)
        self._build_review(review_panel)

        self.status = tk.StringVar(value="Connecting to the isolated Firebird test backend…")
        ttk.Label(self.root, textvariable=self.status, wraplength=1300).pack(
            fill="x", padx=10, pady=(0, 10)
        )

    def _build_queue(self, parent: ttk.Frame) -> None:
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, padx=6, pady=6)
        columns = ("video_filename", "video_type", "state", "selected_cells", "missing")
        self.queue = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        labels = {
            "video_filename": "Video file",
            "video_type": "Type",
            "state": "Where it is",
            "selected_cells": "Cells",
            "missing": "Cells missing TOMLs",
        }
        widths = {"video_filename": 360, "video_type": 65, "state": 150, "selected_cells": 65, "missing": 115}
        for column in columns:
            self.queue.heading(
                column, text=labels[column],
                command=lambda chosen=column: self.sort_queue(chosen),
            )
            self.queue.column(column, width=widths[column], minwidth=55, stretch=True)
        vertical = ttk.Scrollbar(
            frame, orient="vertical", command=self.queue.yview,
            style="R9.Vertical.TScrollbar",
        )
        horizontal = ttk.Scrollbar(
            frame, orient="horizontal", command=self.queue.xview,
            style="R9.Horizontal.TScrollbar",
        )
        self.queue.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.queue.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.queue.bind("<<TreeviewSelect>>", self.select_video)

    def _build_review(self, parent: ttk.Frame) -> None:
        notebook = ttk.Notebook(parent)
        notebook.pack(fill="both", expand=True, padx=6, pady=(6, 0))
        setup_tab = ttk.Frame(notebook)
        toml_tab = ttk.Frame(notebook)
        notebook.add(setup_tab, text="Video and occupied cells")
        notebook.add(toml_tab, text="TOML matches")

        canvas = tk.Canvas(setup_tab, highlightthickness=0)
        scroll = ttk.Scrollbar(
            setup_tab, orient="vertical", command=canvas.yview,
            style="R9.Vertical.TScrollbar",
        )
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        content = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=content, anchor="nw")
        content.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))

        self.review_title = tk.StringVar(value="Select a video from the left.")
        ttk.Label(content, textvariable=self.review_title, font=("", 13, "bold"), wraplength=700).pack(
            fill="x", padx=8, pady=(8, 4)
        )
        self.image_label = ttk.Label(
            content, text="The verified still will appear here.", anchor="center", cursor="hand2"
        )
        self.image_label.pack(fill="x", padx=8, pady=4)
        self.image_label.bind("<Button-1>", lambda _event: self.open_fullscreen())
        ttk.Button(content, text="Open still full screen", command=self.open_fullscreen).pack(anchor="w", padx=8)

        type_row = ttk.Frame(content)
        type_row.pack(fill="x", padx=8, pady=7)
        ttk.Label(type_row, text="Video type:").pack(side="left")
        self.video_type = tk.StringVar(value="fight")
        type_picker = ttk.Combobox(
            type_row, textvariable=self.video_type, values=("ba", "fight"),
            state="readonly", width=10,
        )
        type_picker.pack(side="left", padx=6)
        type_picker.bind("<<ComboboxSelected>>", lambda _event: self.render_review())

        cell_header = ttk.Frame(content)
        cell_header.pack(fill="x", padx=8)
        ttk.Label(cell_header, text="Occupied cells", font=("", 12, "bold")).pack(side="left")
        ttk.Button(cell_header, text="Check all", command=lambda: self.set_all_cells(True)).pack(side="right")
        ttk.Button(cell_header, text="Uncheck all", command=lambda: self.set_all_cells(False)).pack(side="right", padx=6)
        self.cells_frame = ttk.Frame(content)
        self.cells_frame.pack(fill="x", padx=8, pady=5)

        toml_header = ttk.Frame(toml_tab)
        toml_header.pack(fill="x", padx=8, pady=(8, 2))
        ttk.Label(
            toml_header,
            text="TOMLs that reference this video",
            font=("", 12, "bold"),
        ).pack(side="left")
        ttk.Label(
            toml_tab,
            text=(
                "Suggestions are evidence only. Select the TOMLs you approve "
                "for the occupied cells checked on the first tab. Click any "
                "column heading to sort."
            ),
            wraplength=700,
        ).pack(anchor="w", padx=8)
        toml_frame = ttk.Frame(toml_tab)
        toml_frame.pack(fill="both", expand=True, padx=8, pady=5)
        columns = ("cell", "status", "file", "evidence")
        self.tomls = ttk.Treeview(toml_frame, columns=columns, show="headings", selectmode="extended", height=9)
        for column, label, width in (
            ("cell", "Cell", 55), ("status", "Relationship", 105),
            ("file", "TOML file", 300), ("evidence", "Why it was suggested", 330),
        ):
            self.tomls.heading(
                column,
                text=label,
                command=lambda chosen=column: self.sort_toml_table(chosen),
            )
            self.tomls.column(column, width=width, minwidth=50, stretch=True)
        toml_vertical = ttk.Scrollbar(
            toml_frame, orient="vertical", command=self.tomls.yview,
            style="R9.Vertical.TScrollbar",
        )
        toml_horizontal = ttk.Scrollbar(
            toml_frame, orient="horizontal", command=self.tomls.xview,
            style="R9.Horizontal.TScrollbar",
        )
        self.tomls.configure(yscrollcommand=toml_vertical.set, xscrollcommand=toml_horizontal.set)
        self.tomls.grid(row=0, column=0, sticky="nsew")
        toml_vertical.grid(row=0, column=1, sticky="ns")
        toml_horizontal.grid(row=1, column=0, sticky="ew")
        toml_frame.rowconfigure(0, weight=1)
        toml_frame.columnconfigure(0, weight=1)
        self.tomls.bind("<<TreeviewSelect>>", lambda _event: self.update_summary())
        buttons = ttk.Frame(toml_tab)
        buttons.pack(fill="x", padx=8)
        ttk.Button(buttons, text="Select suggested matches", command=self.select_suggestions).pack(side="left")
        ttk.Button(buttons, text="Clear TOML selections", command=lambda: self.tomls.selection_remove(self.tomls.selection())).pack(side="left", padx=6)
        footer = ttk.Frame(parent)
        footer.pack(fill="x", padx=8, pady=8)
        self.review_summary = tk.StringVar(
            value="Nothing is saved until you approve the setup."
        )
        ttk.Label(footer, textvariable=self.review_summary, wraplength=700).pack(
            side="left", fill="x", expand=True
        )
        self.save_button = ttk.Button(
            footer, text="Approve this video setup", command=self.save_setup
        )
        self.save_button.pack(side="right", padx=(8, 0))
        self.save_button.configure(state="disabled")

    def background(self, label: str, work: Callable[[], Any], done: Callable[[Any], None]) -> None:
        if self.busy:
            return
        self.busy = True
        self.status.set(label)
        self.log_lines.append(label)
        self.refresh_button.configure(state="disabled")
        self.scan_button.configure(state="disabled")

        def run() -> None:
            try:
                result = work()
            except Exception as error:
                self.root.after(0, lambda captured=error: self.failed(captured))
            else:
                self.root.after(0, lambda: self.finished(result, done))

        threading.Thread(target=run, daemon=True).start()

    def finished(self, result: Any, done: Callable[[Any], None]) -> None:
        self.busy = False
        self.refresh_button.configure(state="normal")
        self.scan_button.configure(state="normal")
        done(result)

    def failed(self, error: Exception) -> None:
        self.busy = False
        self.refresh_button.configure(state="normal")
        self.scan_button.configure(state="normal")
        self.status.set(f"Could not complete the request: {error}")
        self.log_lines.append(f"ERROR: {type(error).__name__}: {error}")
        messagebox.showerror("Firebird request failed", str(error))

    def show_diagnostics(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("R9 diagnostic log — copy this when asking for help")
        window.geometry("900x480")
        frame = ttk.Frame(window)
        frame.pack(fill="both", expand=True, padx=8, pady=8)
        text = tk.Text(frame, wrap="none", font=("Menlo", 11))
        vertical = ttk.Scrollbar(
            frame, orient="vertical", command=text.yview,
            style="R9.Vertical.TScrollbar",
        )
        horizontal = ttk.Scrollbar(
            frame, orient="horizontal", command=text.xview,
            style="R9.Horizontal.TScrollbar",
        )
        text.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        text.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        text.insert("1.0", "\n".join(self.log_lines) or "No diagnostic events yet.")
        text.configure(state="disabled")
        ttk.Button(
            window,
            text="Copy log",
            command=lambda: self.copy_diagnostics(),
        ).pack(anchor="w", padx=8, pady=(0, 8))

    def copy_diagnostics(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(self.log_lines))
        self.status.set("Diagnostic log copied to the clipboard.")

    def refresh_queue(self) -> None:
        self.background("Reading the central Firebird folders…", self.service.pipeline_queue, self.show_queue)

    def show_queue(self, rows: list[dict[str, Any]]) -> None:
        self.all_rows = rows
        self.render_queue()
        self.status.set(
            f"Found {len(rows)} video(s). Selecting a video is read-only until you click Approve this video setup."
        )

    def scan_folders(self) -> None:
        self.background("Recursively scanning approved Firebird folders…", self.service.scan_and_list, self.scan_finished)

    def scan_finished(self, result: dict[str, Any]) -> None:
        self.status.set(scan_summary(result))
        self.background("Refreshing videos after the scan…", self.service.pipeline_queue, self.show_queue)

    def sort_queue(self, column: str) -> None:
        if self.sort_column == column:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_column = column
            self.sort_reverse = False
        self.render_queue()

    def render_queue(self) -> None:
        if not hasattr(self, "queue"):
            return
        self.queue.delete(*self.queue.get_children())
        self.visible_rows.clear()
        rows = [row for row in self.all_rows if row_matches(row, self.query.get(), self.video_filter.get())]
        key = "missing" if self.sort_column == "missing" else self.sort_column
        rows.sort(
            key=lambda row: missing_toml_count(row) if key == "missing" else str(row.get(key, "")).casefold(),
            reverse=self.sort_reverse,
        )
        for row in rows:
            item = self.queue.insert("", "end", values=(
                row["video_filename"], row["video_type"], row["state"],
                row.get("selected_cells", 0), missing_toml_count(row),
            ))
            self.visible_rows[item] = row

    def select_video(self, _event: object = None) -> None:
        selection = self.queue.selection()
        if len(selection) != 1 or self.busy:
            return
        row = self.visible_rows[selection[0]]
        self.review = None
        self.review_video_path = row["video_path"]
        self.full_image = None
        self.preview_image = None
        self.image_label.configure(image="", text="Loading a verified still from Firebird…")
        self.review_title.set(f"{row['video_filename']} — finding cells and TOMLs…")
        self.save_button.configure(state="disabled")
        self.background(
            f"Reading setup evidence for {row['video_filename']}…",
            lambda: self.service.review_video_setup(row["video_path"]),
            lambda review: self.show_review(review, row),
        )

    def show_review(self, review: dict[str, Any], queue_row: dict[str, Any]) -> None:
        if review["video_path"] != self.review_video_path:
            return
        self.review = review
        self.video_type.set(review["video_type"] if review["video_type"] in {"ba", "fight"} else queue_row["video_type"])
        self.review_title.set(
            f"{review['video_filename']} — {queue_row['state']}. Next: confirm the occupied cells and TOMLs below."
        )
        self.render_review()
        self.save_button.configure(state="normal")
        self.background(
            "Preparing or downloading the verified still…",
            lambda: self.service.prepare_review_still(review["video_path"]),
            self.show_still,
        )

    def render_review(self) -> None:
        if self.review is None:
            return
        for child in self.cells_frame.winfo_children():
            child.destroy()
        existing = {cell["cell_label"] for cell in self.review["cells"] if cell["selected"]}
        self.cell_variables = {}
        labels = layout_position_labels(self.video_type.get())
        columns = 5 if self.video_type.get() == "ba" else 4
        for index, label in enumerate(labels):
            variable = tk.BooleanVar(value=label in existing)
            variable.trace_add("write", lambda *_args: self.update_summary())
            self.cell_variables[label] = variable
            ttk.Checkbutton(self.cells_frame, text=label, variable=variable).grid(
                row=index // columns, column=index % columns, sticky="w", padx=11, pady=3
            )
        self.render_tomls()
        self.update_summary()

    def render_tomls(self) -> None:
        if self.review is None:
            return
        self.tomls.delete(*self.tomls.get_children())
        self.toml_rows.clear()
        for toml in sorted_tomls(
            self.review["tomls"],
            self.toml_sort_column,
            self.toml_sort_reverse,
        ):
            item = self.tomls.insert("", "end", values=(
                toml.get("suggested_cell_label") or "—", toml["status"],
                toml["toml_filename"], toml["evidence"],
            ))
            self.toml_rows[item] = toml

    def sort_toml_table(self, column: str) -> None:
        selected_paths = {
            self.toml_rows[item]["toml_path"]
            for item in self.tomls.selection()
            if item in self.toml_rows
        }
        if self.toml_sort_column == column:
            self.toml_sort_reverse = not self.toml_sort_reverse
        else:
            self.toml_sort_column = column
            self.toml_sort_reverse = False
        self.render_tomls()
        selections = [
            item
            for item, row in self.toml_rows.items()
            if row["toml_path"] in selected_paths
        ]
        self.tomls.selection_set(selections)
        self.update_summary()

    def set_all_cells(self, selected: bool) -> None:
        for variable in self.cell_variables.values():
            variable.set(selected)

    def select_suggestions(self) -> None:
        selected_cells = {label for label, variable in self.cell_variables.items() if variable.get()}
        items = [
            item for item, toml in self.toml_rows.items()
            if toml["status"] == "Suggested" and toml.get("suggested_cell_label") in selected_cells
        ]
        self.tomls.selection_set(items)
        self.update_summary()

    def update_summary(self) -> None:
        if not self.cell_variables:
            return
        cells = {label for label, variable in self.cell_variables.items() if variable.get()}
        chosen = {self.toml_rows[item].get("suggested_cell_label") for item in self.tomls.selection() if item in self.toml_rows}
        already = {
            toml.get("suggested_cell_label") for toml in (self.review or {}).get("tomls", [])
            if toml["status"] == "Already approved"
        }
        missing = cells - chosen - already
        self.review_summary.set(
            f"Selected {len(cells)} occupied cell(s); {len(chosen)} suggested TOML(s) selected now; "
            f"{len(already & cells)} already approved; {len(missing)} selected cell(s) still lack an approved TOML."
        )

    def show_still(self, preview: StillPreview) -> None:
        if preview.video_path != self.review_video_path:
            return
        image = tk.PhotoImage(file=str(preview.local_cache_path))
        self.full_image = image
        factor = max(1, (image.width() + 699) // 700, (image.height() + 349) // 350)
        self.preview_image = image.subsample(factor, factor) if factor > 1 else image
        self.image_label.configure(image=self.preview_image, text="")
        self.status.set(f"Verified still loaded from frame {preview.frame_number}. Click it for full screen.")

    def open_fullscreen(self) -> None:
        if self.full_image is None:
            messagebox.showinfo("Still image", "The verified still has not loaded yet.")
            return
        window = tk.Toplevel(self.root)
        window.title("Verified Firebird still — zoom and pan")
        window.attributes("-fullscreen", True)
        toolbar = ttk.Frame(window)
        toolbar.pack(fill="x", padx=8, pady=8)
        ttk.Label(
            toolbar,
            text=(
                "Scroll to zoom · drag the image or use the scrollbars to pan · "
                "Escape closes"
            ),
        ).pack(side="left")
        zoom_label = tk.StringVar(value="100%")
        ttk.Label(toolbar, textvariable=zoom_label, width=7).pack(
            side="right", padx=6
        )

        frame = ttk.Frame(window)
        frame.pack(fill="both", expand=True)
        canvas = tk.Canvas(
            frame, background="black", highlightthickness=0, cursor="fleur"
        )
        vertical = ttk.Scrollbar(
            frame, orient="vertical", command=canvas.yview,
            style="R9.Vertical.TScrollbar",
        )
        horizontal = ttk.Scrollbar(
            frame, orient="horizontal", command=canvas.xview,
            style="R9.Horizontal.TScrollbar",
        )
        canvas.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)

        state: dict[str, Any] = {"index": ZOOM_LEVELS.index(1.0), "image": None}

        def render() -> None:
            factor = ZOOM_LEVELS[state["index"]]
            displayed = zoomed_photo(self.full_image, factor)
            state["image"] = displayed
            canvas.delete("all")
            canvas.create_image(0, 0, image=displayed, anchor="nw")
            canvas.configure(scrollregion=(0, 0, displayed.width(), displayed.height()))
            zoom_label.set(f"{round(factor * 100)}%")

        def change_zoom(direction: int) -> None:
            state["index"] = max(
                0, min(len(ZOOM_LEVELS) - 1, state["index"] + direction)
            )
            render()

        def fit_window() -> None:
            window.update_idletasks()
            available_width = max(1, canvas.winfo_width() - 30)
            available_height = max(1, canvas.winfo_height() - 30)
            desired = min(
                available_width / self.full_image.width(),
                available_height / self.full_image.height(),
            )
            state["index"] = min(
                range(len(ZOOM_LEVELS)),
                key=lambda index: abs(ZOOM_LEVELS[index] - desired),
            )
            render()

        ttk.Button(toolbar, text="Close", command=window.destroy).pack(side="right")
        ttk.Button(toolbar, text="Zoom +", command=lambda: change_zoom(1)).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(toolbar, text="Zoom −", command=lambda: change_zoom(-1)).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(
            toolbar,
            text="100%",
            command=lambda: (state.update(index=ZOOM_LEVELS.index(1.0)), render()),
        ).pack(side="right", padx=(6, 0))
        ttk.Button(toolbar, text="Fit window", command=fit_window).pack(
            side="right", padx=(6, 0)
        )

        canvas.bind("<ButtonPress-1>", lambda event: canvas.scan_mark(event.x, event.y))
        canvas.bind(
            "<B1-Motion>",
            lambda event: canvas.scan_dragto(event.x, event.y, gain=1),
        )
        canvas.bind(
            "<MouseWheel>",
            lambda event: change_zoom(1 if event.delta > 0 else -1),
        )
        window.bind("<Escape>", lambda _event: window.destroy())
        window.after(50, fit_window)

    def save_setup(self) -> None:
        if self.review is None:
            return
        cells = {label for label, variable in self.cell_variables.items() if variable.get()}
        if not cells:
            messagebox.showwarning("Occupied cells", "Select at least one occupied cell.")
            return
        selected_paths = {
            self.toml_rows[item]["toml_path"] for item in self.tomls.selection()
            if item in self.toml_rows
        }
        try:
            attachments = suggested_attachments(self.review["tomls"], selected_paths, cells)
        except ValueError as error:
            messagebox.showwarning("TOML selections", str(error))
            return
        missing = len(cells) - len(attachments) - sum(
            1 for toml in self.review["tomls"]
            if toml["status"] == "Already approved" and toml.get("suggested_cell_label") in cells
        )
        message = (
            f"Approve setup for {self.review['video_filename']}?\n\n"
            f"Type: {self.video_type.get()}\nOccupied cells: {', '.join(sorted(cells))}\n"
            f"New TOML matches being approved: {len(attachments)}\n"
            f"Selected cells still missing a TOML: {max(0, missing)}\n\n"
            "Firebird will preserve source files and create only missing registry records."
        )
        if not messagebox.askyesno("Approve reviewed setup", message):
            return
        self.background(
            "Saving the explicitly approved setup on Firebird…",
            lambda: self.service.approve_video_setup(
                video_path=self.review["video_path"], video_type=self.video_type.get(),
                cell_labels=sorted(cells), toml_attachments=attachments,
            ),
            self.setup_saved,
        )

    def setup_saved(self, result: dict[str, Any]) -> None:
        self.status.set(
            f"Setup saved: {result['workflow_status']}. Created {result.get('created_targets', 0)} missing target(s) "
            f"and approved {result.get('imported_tomls', 0)} TOML match(es)."
        )
        self.refresh_queue()


def main() -> int:
    root = tk.Tk()
    R9App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
