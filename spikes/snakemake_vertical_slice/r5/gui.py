#!/usr/bin/env python3
"""Thin Mac GUI for the isolated R4 workflow command."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import shlex
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable


DEFAULT_HOST = "firebird"
DEFAULT_REMOTE_DIRECTORY = (
    "/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing/"
    "snakemake_r4/source"
)
DEFAULT_REMOTE_COMMAND = "python3 workflow.py --config firebird_config.json"


def available_actions(state: str) -> tuple[str, ...]:
    return {
        "READY_FOR_QC": ("open_review", "approve", "reject"),
        "APPROVED_AWAITING_INCORPORATION": ("open_review", "preview"),
        "REJECTED_NEEDS_CORRECTION": ("open_review", "retry"),
        "FAILED_NEEDS_ATTENTION": ("open_review", "retry"),
        "RETRY_REQUESTED": ("open_review",),
        "INCORPORATED_IN_TEST_COPY": ("open_review",),
        "ARTIFACT_HASH_MISMATCH": (),
    }.get(state, ())


def remote_shell_command(
    remote_directory: str, base_command: str, arguments: list[str]
) -> str:
    command = shlex.split(base_command) + arguments
    return f"cd {shlex.quote(remote_directory)} && {shlex.join(command)}"


class WorkflowGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("IDtracker Workflow — R5 Test")
        self.root.geometry("1200x800")
        self.root.minsize(900, 620)
        self.rows: dict[str, dict[str, Any]] = {}
        self.busy = False
        self.log_lines: list[str] = []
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
        columns = ("target", "state", "next", "integrity", "event")
        self.tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", selectmode="browse"
        )
        headings = {
            "target": "Target / video",
            "state": "Current stage",
            "next": "Next action",
            "integrity": "Artifacts",
            "event": "Event",
        }
        widths = {
            "target": 430,
            "state": 240,
            "next": 220,
            "integrity": 100,
            "event": 70,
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
            return
        self.summary.set(
            f"{row['target']} — {row['state']}. Next: {row['next']}."
        )
        self._set_actions(available_actions(row["state"]))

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
        for row in rows:
            item = self.tree.insert(
                "",
                "end",
                values=(
                    row["target"],
                    row["state"],
                    row["next"],
                    "Verified" if row["artifacts_valid"] else "STOP",
                    row["event_id"],
                ),
            )
            self.rows[item] = row
        self.summary.set(f"{len(rows)} target(s). Select one to continue.")
        self._set_actions(())

    def open_review(self) -> None:
        row = self._selected()
        if not row:
            return
        remote_path = row["review"]
        local = Path(tempfile.gettempdir()) / f"idtracker-review-{row['event_id']}.pdf"

        def download() -> Path:
            command = [
                "scp",
                "-q",
                f"{self.host.get()}:{remote_path}",
                str(local),
            ]
            self.log("$ " + shlex.join(command))
            completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)
            if completed.stderr.strip():
                self.log("stderr:\n" + completed.stderr.strip())
            if completed.returncode or not local.is_file():
                raise RuntimeError("PDF download failed")
            return local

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
            lambda _result: self.refresh(),
        )

    def retry(self) -> None:
        row = self._selected()
        if not row:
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

    def preview(self) -> None:
        row = self._selected()
        if not row:
            return
        dataset = simpledialog.askstring(
            "Copied test dataset",
            "Firebird path to the COPIED test CSV:",
            parent=self.root,
        )
        if not dataset:
            return
        output = simpledialog.askstring(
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
