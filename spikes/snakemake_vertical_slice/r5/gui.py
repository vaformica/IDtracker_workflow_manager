#!/usr/bin/env python3
"""Thin Mac GUI for the isolated R4 workflow command."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable


DEFAULT_HOST = "firebird"
DEFAULT_REMOTE_DIRECTORY = (
    "/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing/"
    "snakemake_r4/source"
)
DEFAULT_REMOTE_COMMAND = (
    "python3 workflow.py --config "
    "/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing/"
    "snakemake_r8/source/r4_test_config.json"
)
PREFETCH_LIMIT = 5
CACHE_DIRECTORY = (
    Path.home() / "Library" / "Caches" / "IDtrackerWorkflowManager" / "reviews"
)


def available_actions(state: str) -> tuple[str, ...]:
    return {
        "READY_FOR_IDTRACKER": ("details", "submit"),
        "READY_FOR_POSTPROCESSING": ("details", "run_analysis"),
        "QUEUED": ("details",),
        "RUNNING": ("details",),
        "POSTPROCESSING": ("details",),
        "READY_FOR_QC": ("details", "open_review", "approve", "reject"),
        "APPROVED_AWAITING_INCORPORATION": (
            "details",
            "open_review",
            "preview",
        ),
        "REJECTED_NEEDS_CORRECTION": ("details", "open_review", "retry"),
        "FAILED_NEEDS_ATTENTION": ("details", "retry"),
        "RETRY_REQUESTED": ("details", "open_review"),
        "INCORPORATED_IN_TEST_COPY": ("details", "open_review"),
        "ARTIFACT_HASH_MISMATCH": ("details",),
    }.get(state, ())


def remote_shell_command(
    remote_directory: str, base_command: str, arguments: list[str]
) -> str:
    command = shlex.split(base_command) + arguments
    return f"cd {shlex.quote(remote_directory)} && {shlex.join(command)}"


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cached_review_path(review_sha256: str, cache_directory: Path) -> Path:
    if len(review_sha256) != 64 or any(
        character not in "0123456789abcdef" for character in review_sha256
    ):
        raise ValueError("invalid review SHA-256")
    return cache_directory / f"{review_sha256}.pdf"


def next_review_target(
    rows: list[dict[str, Any]], completed_target: str
) -> str | None:
    for row in rows:
        if (
            row["target"] != completed_target
            and row["state"] == "READY_FOR_QC"
            and row["artifacts_valid"]
        ):
            return row["target"]
    return None


class WorkflowGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("IDtracker Workflow — R5 Test")
        self.root.geometry("1200x800")
        self.root.minsize(900, 620)
        self.rows: dict[str, dict[str, Any]] = {}
        self.busy = False
        self.log_lines: list[str] = []
        self.pending_advance_from: str | None = None
        self.prefetch_generation = 0
        self.cache_lock = threading.Lock()
        self.poll_after_id: str | None = None
        CACHE_DIRECTORY.mkdir(parents=True, exist_ok=True)
        self._build()
        self.root.after(200, self.refresh)

    def _build(self) -> None:
        style = ttk.Style(self.root)
        style.configure("Treeview", rowheight=28)
        style.configure("Large.Vertical.TScrollbar", width=24, arrowsize=24)
        style.configure("Large.Horizontal.TScrollbar", width=24, arrowsize=24)

        connection = ttk.LabelFrame(self.root, text="Firebird SSH connection")
        connection.pack(fill="x", padx=10, pady=(10, 5))
        ttk.Label(connection, text="Host / SSH alias").grid(
            row=0, column=0, sticky="w", padx=6
        )
        self.host = tk.StringVar(value=DEFAULT_HOST)
        ttk.Entry(connection, textvariable=self.host, width=22).grid(
            row=1, column=0, sticky="ew", padx=6, pady=(0, 6)
        )
        ttk.Label(connection, text="Remote R4 folder").grid(
            row=0, column=1, sticky="w", padx=6
        )
        self.remote_directory = tk.StringVar(value=DEFAULT_REMOTE_DIRECTORY)
        ttk.Entry(connection, textvariable=self.remote_directory).grid(
            row=1, column=1, sticky="ew", padx=6, pady=(0, 6)
        )
        self.refresh_button = ttk.Button(
            connection, text="Refresh queue", command=self.refresh
        )
        self.refresh_button.grid(row=1, column=2, padx=8, pady=(0, 6))
        connection.columnconfigure(1, weight=1)

        main = ttk.Panedwindow(self.root, orient="vertical")
        main.pack(fill="both", expand=True, padx=10, pady=5)
        workflow = ttk.Frame(main)
        diagnostics = ttk.LabelFrame(
            main, text="Diagnostic log — copy this when asking for help"
        )
        main.add(workflow, weight=3)
        main.add(diagnostics, weight=1)

        ttk.Label(
            workflow,
            text="Workflow queue",
            font=("", 15, "bold"),
        ).pack(anchor="w", pady=(0, 4))
        ttk.Label(
            workflow,
            text=(
                "Select one target. Only actions valid for its current stage "
                "will be enabled."
            ),
        ).pack(anchor="w", pady=(0, 7))

        table_frame = ttk.Frame(workflow)
        table_frame.pack(fill="both", expand=True)
        columns = ("target", "where", "action", "warning")
        self.tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", selectmode="browse"
        )
        headings = {
            "target": "Target / video",
            "where": "Where it is in the pipeline",
            "action": "What you need to do",
            "warning": "Warning",
        }
        widths = {
            "target": 430,
            "where": 300,
            "action": 300,
            "warning": 110,
        }
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(
                column, width=widths[column], minwidth=80, stretch=True
            )
        vertical = ttk.Scrollbar(
            table_frame,
            orient="vertical",
            command=self.tree.yview,
            style="Large.Vertical.TScrollbar",
        )
        horizontal = ttk.Scrollbar(
            table_frame,
            orient="horizontal",
            command=self.tree.xview,
            style="Large.Horizontal.TScrollbar",
        )
        self.tree.configure(
            yscrollcommand=vertical.set, xscrollcommand=horizontal.set
        )
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        self.tree.bind("<<TreeviewSelect>>", self._selection_changed)

        self.summary = tk.StringVar(value="Select a target.")
        ttk.Label(
            workflow, textvariable=self.summary, wraplength=1100
        ).pack(fill="x", pady=7)
        actions = ttk.Frame(workflow)
        actions.pack(fill="x")
        self.action_buttons = {
            "details": ttk.Button(
                actions, text="Details…", command=self.show_details
            ),
            "submit": ttk.Button(
                actions, text="Submit to IDtracker", command=self.submit_idtracker
            ),
            "run_analysis": ttk.Button(
                actions,
                text="Run Python analysis",
                command=self.run_analysis,
            ),
            "open_review": ttk.Button(
                actions, text="Open review PDF", command=self.open_review
            ),
            "approve": ttk.Button(
                actions, text="Approve", command=lambda: self.decide("APPROVED")
            ),
            "reject": ttk.Button(
                actions, text="Reject…", command=lambda: self.decide("REJECTED")
            ),
            "retry": ttk.Button(
                actions, text="Request retry…", command=self.retry
            ),
            "preview": ttk.Button(
                actions,
                text="Preview test incorporation…",
                command=self.preview,
            ),
        }
        for button in self.action_buttons.values():
            button.pack(side="left", padx=(0, 8))
        self._set_actions(())
        self.action_hint = tk.StringVar(
            value="Select a target to see its available actions."
        )
        ttk.Label(
            workflow,
            textvariable=self.action_hint,
            wraplength=1100,
        ).pack(fill="x", pady=(6, 0))

        log_frame = ttk.Frame(diagnostics)
        log_frame.pack(fill="both", expand=True, padx=6, pady=6)
        self.log_text = tk.Text(
            log_frame, height=9, wrap="none", font=("Menlo", 11)
        )
        log_vertical = ttk.Scrollbar(
            log_frame,
            orient="vertical",
            command=self.log_text.yview,
            style="Large.Vertical.TScrollbar",
        )
        log_horizontal = ttk.Scrollbar(
            log_frame,
            orient="horizontal",
            command=self.log_text.xview,
            style="Large.Horizontal.TScrollbar",
        )
        self.log_text.configure(
            yscrollcommand=log_vertical.set,
            xscrollcommand=log_horizontal.set,
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_vertical.grid(row=0, column=1, sticky="ns")
        log_horizontal.grid(row=1, column=0, sticky="ew")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        log_actions = ttk.Frame(diagnostics)
        log_actions.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Button(log_actions, text="Copy diagnostic log", command=self.copy_log).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(log_actions, text="Save diagnostic log…", command=self.save_log).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(log_actions, text="Clear log", command=self.clear_log).pack(
            side="left"
        )

    def log(self, message: str) -> None:
        if threading.current_thread() is not threading.main_thread():
            self.root.after(0, lambda: self.log(message))
            return
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        line = f"[{timestamp}] {message}"
        self.log_lines.append(line)
        self.log_text.insert("end", line + "\n")
        self.log_text.see("end")

    def _selected(self) -> dict[str, Any] | None:
        selected = self.tree.selection()
        return self.rows.get(selected[0]) if selected else None

    def _selection_changed(self, _event: object = None) -> None:
        row = self._selected()
        if row is None:
            self.summary.set("Select a target.")
            self._set_actions(())
            self.action_hint.set(
                "Select a target to see its available actions."
            )
            return
        self.summary.set(
            f"{row['target']} — {row['where']}. {row['action']}."
        )
        enabled = available_actions(row["state"])
        self._set_actions(enabled)
        friendly = {
            "details": "Details",
            "submit": "Submit to IDtracker",
            "run_analysis": "Run Python analysis",
            "open_review": "Open review PDF",
            "approve": "Approve",
            "reject": "Reject",
            "retry": "Request retry",
            "preview": "Preview incorporation",
        }
        self.action_hint.set(
            "Available now: "
            + ", ".join(friendly[name] for name in enabled)
            + f". Other buttons are disabled because this file is at: {row['where']}."
        )

    def _set_actions(self, enabled: tuple[str, ...]) -> None:
        for name, button in self.action_buttons.items():
            button.configure(state="normal" if name in enabled else "disabled")

    def _remote(self, arguments: list[str]) -> Any:
        remote = remote_shell_command(
            self.remote_directory.get(), DEFAULT_REMOTE_COMMAND, arguments
        )
        command = ["ssh", "-o", "BatchMode=yes", self.host.get(), remote]
        self.log("$ " + shlex.join(command))
        completed = subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=120
        )
        if completed.stdout.strip():
            self.log("stdout:\n" + completed.stdout.strip())
        if completed.stderr.strip():
            self.log("stderr:\n" + completed.stderr.strip())
        if completed.returncode:
            raise RuntimeError(
                f"SSH command failed with code {completed.returncode}"
            )
        return json.loads(completed.stdout)

    def _background(
        self, label: str, work: Callable[[], Any], complete: Callable[[Any], None]
    ) -> None:
        if self.busy:
            return
        self.busy = True
        self.refresh_button.configure(state="disabled")
        self.log(label)

        def run() -> None:
            try:
                result = work()
            except Exception as error:
                self.root.after(
                    0,
                    lambda captured=error: self._failed(label, captured),
                )
            else:
                self.root.after(0, lambda: self._finished(result, complete))

        threading.Thread(target=run, daemon=True).start()

    def _finished(self, result: Any, complete: Callable[[Any], None]) -> None:
        self.busy = False
        self.refresh_button.configure(state="normal")
        complete(result)

    def _failed(self, label: str, error: Exception) -> None:
        self.busy = False
        self.refresh_button.configure(state="normal")
        self.log(f"ERROR during {label}: {type(error).__name__}: {error}")
        messagebox.showerror(
            "Workflow error",
            f"{error}\n\nCopy the diagnostic log below and send it for help.",
        )

    def refresh(self) -> None:
        self._background("Refreshing workflow queue", lambda: self._remote(["status"]), self._show_rows)

    def _show_rows(self, rows: list[dict[str, Any]]) -> None:
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        item_by_target: dict[str, str] = {}
        for row in rows:
            item = self.tree.insert(
                "",
                "end",
                values=(
                    row["target"],
                    row["where"],
                    row["action"],
                    "" if row["artifacts_valid"] else "STOP",
                ),
            )
            self.rows[item] = row
            item_by_target[row["target"]] = item
        self.summary.set(f"{len(rows)} file target(s). Select one to continue.")
        self._set_actions(())
        self.action_hint.set(
            "Select a target to see why each action is enabled or disabled."
        )
        if self.pending_advance_from:
            target = next_review_target(rows, self.pending_advance_from)
            self.pending_advance_from = None
            if target and target in item_by_target:
                item = item_by_target[target]
                self.tree.selection_set(item)
                self.tree.focus(item)
                self.tree.see(item)
                self._selection_changed()
                self.root.after(100, self.open_review)
        self._prefetch(rows)
        if self.poll_after_id is not None:
            self.root.after_cancel(self.poll_after_id)
            self.poll_after_id = None
        if any(row["state"] in {"QUEUED", "RUNNING"} for row in rows):
            self.poll_after_id = self.root.after(10000, self.refresh)

    def _cache_state(self, row: dict[str, Any]) -> str:
        try:
            cached = cached_review_path(
                row["review_sha256"], CACHE_DIRECTORY
            )
        except (KeyError, ValueError):
            return "Unavailable"
        if cached.is_file() and sha256_path(cached) == row["review_sha256"]:
            return "Cached"
        return "Not cached"

    def _download_review(self, row: dict[str, Any]) -> Path:
        with self.cache_lock:
            return self._download_review_locked(row)

    def _download_review_locked(self, row: dict[str, Any]) -> Path:
        cached = cached_review_path(row["review_sha256"], CACHE_DIRECTORY)
        if cached.is_file():
            if sha256_path(cached) == row["review_sha256"]:
                return cached
            cached.unlink()
            self.log(f"Removed invalid cached PDF: {cached}")
        partial = cached.with_suffix(".partial")
        partial.unlink(missing_ok=True)
        command = [
            "scp",
            "-q",
            f"{self.host.get()}:{row['review']}",
            str(partial),
        ]
        self.log("$ " + shlex.join(command))
        completed = subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=120
        )
        if completed.stderr.strip():
            self.log("stderr:\n" + completed.stderr.strip())
        if completed.returncode or not partial.is_file():
            partial.unlink(missing_ok=True)
            raise RuntimeError("PDF download failed")
        if sha256_path(partial) != row["review_sha256"]:
            partial.unlink()
            raise RuntimeError("downloaded PDF hash does not match Firebird")
        partial.replace(cached)
        return cached

    def _prefetch(self, rows: list[dict[str, Any]]) -> None:
        candidates = [
            row
            for row in rows
            if row["artifacts_valid"]
            and row["state"]
            in {
                "READY_FOR_QC",
                "APPROVED_AWAITING_INCORPORATION",
                "INCORPORATED_IN_TEST_COPY",
            }
            and self._cache_state(row) != "Cached"
        ][:PREFETCH_LIMIT]
        if not candidates:
            return
        self.prefetch_generation += 1
        generation = self.prefetch_generation

        def prefetch() -> None:
            for row in candidates:
                if generation != self.prefetch_generation:
                    return
                try:
                    self._download_review(row)
                except Exception as error:
                    self.log(
                        f"PDF prefetch failed for {row['target']}: {error}"
                    )
                else:
                    self.log(f"Cached review PDF for {row['target']}")
                    self.root.after(
                        0, lambda target=row["target"]: self._mark_cached(target)
                    )

        threading.Thread(target=prefetch, daemon=True).start()

    def _mark_cached(self, target: str) -> None:
        for item, row in self.rows.items():
            if row["target"] == target and self.tree.exists(item):
                return

    def show_details(self) -> None:
        row = self._selected()
        if not row:
            return
        window = tk.Toplevel(self.root)
        window.title(f"Pipeline details — {row['target']}")
        window.geometry("850x600")
        window.minsize(650, 420)
        ttk.Label(
            window,
            text=row["where"],
            font=("", 15, "bold"),
        ).pack(anchor="w", padx=12, pady=(12, 2))
        ttk.Label(window, text=row["action"]).pack(
            anchor="w", padx=12, pady=(0, 10)
        )
        frame = ttk.Frame(window)
        frame.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        text = tk.Text(frame, wrap="none", font=("Menlo", 11))
        vertical = ttk.Scrollbar(
            frame,
            orient="vertical",
            command=text.yview,
            style="Large.Vertical.TScrollbar",
        )
        horizontal = ttk.Scrollbar(
            frame,
            orient="horizontal",
            command=text.xview,
            style="Large.Horizontal.TScrollbar",
        )
        text.configure(
            yscrollcommand=vertical.set, xscrollcommand=horizontal.set
        )
        text.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        detail = {
            "file_target": row["target"],
            "where": row["where"],
            "next_action": row["action"],
            "artifacts_valid": row["artifacts_valid"],
            "review_pdf_cache": self._cache_state(row),
            **row.get("details", {}),
        }
        text.insert("1.0", json.dumps(detail, indent=2, sort_keys=True))
        text.configure(state="disabled")
        if row.get("details", {}).get("attempt_id"):
            ttk.Button(
                window,
                text="Load run log into diagnostics",
                command=lambda: self._load_run_log(row["target"]),
            ).pack(anchor="w", padx=12, pady=(0, 12))

    def _load_run_log(self, target: str) -> None:
        self._background(
            "Loading latest IDtracker run log",
            lambda: self._remote(["run-log", target]),
            self._show_run_log,
        )

    def _show_run_log(self, result: dict[str, Any]) -> None:
        self.log(
            "Latest run log "
            f"({result['attempt_id']} at {result['log_path']}):\n"
            + "\n".join(result["last_lines"])
        )

    def open_review(self) -> None:
        row = self._selected()
        if not row:
            return
        def download() -> Path:
            return self._download_review(row)

        def opened(path: Path) -> None:
            subprocess.run(["open", str(path)], check=False)
            self.log(f"Opened local review copy: {path}")

        self._background("Downloading review PDF", download, opened)

    def decide(self, decision: str) -> None:
        row = self._selected()
        if not row:
            return
        reason = None
        if decision == "REJECTED":
            reason = simpledialog.askstring(
                "Rejection reason",
                "Explain what is wrong and what should be corrected:",
                parent=self.root,
            )
            if not reason:
                return
        if not messagebox.askyesno(
            f"Confirm {decision.lower()}",
            f"{decision.title()} this exact reviewed target?\n\n{row['target']}",
        ):
            return
        arguments = ["decide", row["target"], decision]
        if reason:
            arguments.extend(("--reason", reason))
        self._background(
            f"Recording {decision}",
            lambda: self._remote(arguments),
            lambda _result: self._advance_after_decision(row["target"]),
        )

    def _advance_after_decision(self, target: str) -> None:
        self.pending_advance_from = target
        self.refresh()

    def retry(self) -> None:
        row = self._selected()
        if not row:
            return
        if row.get("details", {}).get("attempt_id"):
            if not messagebox.askyesno(
                "Start a new attempt",
                (
                    "Start a new IDtracker attempt?\n\n"
                    "The failed attempt and its log will be preserved."
                ),
            ):
                return
            self._background(
                "Submitting IDtracker retry",
                lambda: self._remote(["retry-idtracker", row["target"]]),
                lambda _result: self.refresh(),
            )
            return
        stage = simpledialog.askstring(
            "Retry stage",
            "Stage to rerun (for example IDTRACKER or POSTPROCESS):",
            parent=self.root,
        )
        if not stage:
            return
        reason = simpledialog.askstring(
            "Retry reason",
            "Why is this retry needed?",
            parent=self.root,
        )
        if not reason:
            return
        self._background(
            "Requesting retry",
            lambda: self._remote(
                ["retry", row["target"], stage, "--reason", reason]
            ),
            lambda _result: self.refresh(),
        )

    def submit_idtracker(self) -> None:
        row = self._selected()
        if not row:
            return
        if not messagebox.askyesno(
            "Submit to IDtracker",
            (
                "Submit this server-approved target to IDtracker through "
                f"Snakemake and SLURM?\n\n{row['target']}"
            ),
        ):
            return
        self._background(
            "Submitting target to IDtracker",
            lambda: self._remote(["submit-idtracker", row["target"]]),
            lambda _result: self.refresh(),
        )

    def run_analysis(self) -> None:
        row = self._selected()
        if not row:
            return
        if not messagebox.askyesno(
            "Run Python analysis",
            (
                "Run the authoritative post-processing script on Firebird "
                f"for this target?\n\n{row['target']}"
            ),
        ):
            return
        self._background(
            "Submitting Python analysis",
            lambda: self._remote(["submit-idtracker", row["target"]]),
            lambda _result: self.refresh(),
        )

    def preview(self) -> None:
        row = self._selected()
        if not row:
            return
        dataset = row.get("test_dataset") or simpledialog.askstring(
            "Copied test dataset",
            "Firebird path to the COPIED test CSV:",
            parent=self.root,
        )
        if not dataset:
            return
        output = row.get("test_preview_directory") or simpledialog.askstring(
            "Preview folder",
            "New Firebird folder for this preview:",
            parent=self.root,
        )
        if not output:
            return
        self._background(
            "Creating incorporation preview",
            lambda: self._remote(
                [
                    "preview",
                    row["target"],
                    "--dataset",
                    dataset,
                    "--output-directory",
                    output,
                ]
            ),
            self._preview_ready,
        )

    def _preview_ready(self, preview: dict[str, Any]) -> None:
        self.log("Preview created; no dataset change has occurred.")
        if not messagebox.askyesno(
            "Confirm copied-data incorporation",
            (
                f"Rows before: {preview['rows_before']}\n"
                f"Rows added: {preview['rows_added']}\n"
                f"Rows after: {preview['rows_after']}\n\n"
                "Confirm incorporation into the COPIED TEST dataset?"
            ),
        ):
            return
        preview_path = str(
            Path(preview["proposed_dataset_path"]).parent / "preview.json"
        )
        self._background(
            "Confirming copied-data incorporation",
            lambda: self._remote(
                [
                    "confirm",
                    "--preview",
                    preview_path,
                    "--confirmation-token",
                    preview["confirmation_token"],
                ]
            ),
            lambda _result: self.refresh(),
        )

    def copy_log(self) -> None:
        content = "\n".join(self.log_lines)
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.log("Diagnostic log copied to clipboard.")

    def save_log(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="Save diagnostic log",
            defaultextension=".txt",
            initialfile="idtracker-r5-diagnostic-log.txt",
            filetypes=(("Text files", "*.txt"), ("All files", "*")),
        )
        if path:
            Path(path).write_text("\n".join(self.log_lines) + "\n", encoding="utf-8")
            self.log(f"Diagnostic log saved: {path}")

    def clear_log(self) -> None:
        self.log_lines.clear()
        self.log_text.delete("1.0", "end")


def main() -> int:
    root = tk.Tk()
    WorkflowGUI(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
