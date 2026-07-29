#!/usr/bin/env python3
"""Small append-only QC ledger for the Snakemake vertical slice."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS targets (
    target_id TEXT PRIMARY KEY,
    postprocess_receipt TEXT NOT NULL,
    results_path TEXT NOT NULL,
    results_sha256 TEXT NOT NULL,
    review_path TEXT NOT NULL,
    review_sha256 TEXT NOT NULL,
    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id TEXT NOT NULL REFERENCES targets(target_id),
    event_type TEXT NOT NULL CHECK (
        event_type IN ('IMPORTED', 'APPROVED', 'REJECTED', 'FAILED', 'RETRY_REQUESTED')
    ),
    stage TEXT,
    reviewer TEXT NOT NULL,
    reason TEXT,
    results_sha256 TEXT NOT NULL,
    review_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class QCLedger:
    def __init__(self, database: Path):
        database.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(database)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(SCHEMA)

    def close(self) -> None:
        self.connection.close()

    def import_receipt(self, receipt_path: Path, operator: str) -> dict[str, Any]:
        receipt_path = receipt_path.resolve(strict=True)
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        required = {
            "target",
            "results",
            "results_sha256",
            "review",
            "review_sha256",
            "qc_status",
            "production_data_incorporated",
        }
        missing = sorted(required - receipt.keys())
        if missing:
            raise ValueError(f"receipt is missing: {', '.join(missing)}")
        if receipt["qc_status"] != "UNREVIEWED":
            raise ValueError("only an UNREVIEWED receipt may be imported")
        if receipt["production_data_incorporated"] is not False:
            raise ValueError("receipt unexpectedly claims production incorporation")

        results = Path(receipt["results"]).resolve(strict=True)
        review = Path(receipt["review"]).resolve(strict=True)
        if sha256_path(results) != receipt["results_sha256"]:
            raise ValueError("results hash does not match receipt")
        if sha256_path(review) != receipt["review_sha256"]:
            raise ValueError("review hash does not match receipt")

        values = (
            receipt["target"],
            str(receipt_path),
            str(results),
            receipt["results_sha256"],
            str(review),
            receipt["review_sha256"],
        )
        with self.connection:
            existing = self.connection.execute(
                "SELECT * FROM targets WHERE target_id = ?", (receipt["target"],)
            ).fetchone()
            if existing:
                comparable = tuple(
                    existing[key]
                    for key in (
                        "target_id",
                        "postprocess_receipt",
                        "results_path",
                        "results_sha256",
                        "review_path",
                        "review_sha256",
                    )
                )
                if comparable != values:
                    if self.status(receipt["target"])["status"] != "RETRY_REQUESTED":
                        raise ValueError(
                            "target already exists with different artifacts "
                            "and no retry was requested"
                        )
                    self.connection.execute(
                        """
                        UPDATE targets SET
                            postprocess_receipt = ?, results_path = ?,
                            results_sha256 = ?, review_path = ?,
                            review_sha256 = ?, imported_at = CURRENT_TIMESTAMP
                        WHERE target_id = ?
                        """,
                        (
                            str(receipt_path),
                            str(results),
                            receipt["results_sha256"],
                            str(review),
                            receipt["review_sha256"],
                            receipt["target"],
                        ),
                    )
                    self._event(receipt["target"], "IMPORTED", operator)
                    return dict(
                        self.connection.execute(
                            "SELECT * FROM targets WHERE target_id = ?",
                            (receipt["target"],),
                        ).fetchone()
                    )
                return dict(existing)
            self.connection.execute(
                """
                INSERT INTO targets (
                    target_id, postprocess_receipt, results_path, results_sha256,
                    review_path, review_sha256
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            self._event(receipt["target"], "IMPORTED", operator)
        return dict(
            self.connection.execute(
                "SELECT * FROM targets WHERE target_id = ?", (receipt["target"],)
            ).fetchone()
        )

    def _target(self, target_id: str) -> sqlite3.Row:
        row = self.connection.execute(
            "SELECT * FROM targets WHERE target_id = ?", (target_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown target: {target_id}")
        return row

    def _event(
        self,
        target_id: str,
        event_type: str,
        reviewer: str,
        *,
        stage: str | None = None,
        reason: str | None = None,
    ) -> None:
        target = self._target(target_id)
        self.connection.execute(
            """
            INSERT INTO events (
                target_id, event_type, stage, reviewer, reason,
                results_sha256, review_sha256
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                target_id,
                event_type,
                stage,
                reviewer,
                reason,
                target["results_sha256"],
                target["review_sha256"],
            ),
        )

    def decide(
        self, target_id: str, decision: str, reviewer: str, reason: str | None
    ) -> None:
        decision = decision.upper()
        if decision not in {"APPROVED", "REJECTED"}:
            raise ValueError("decision must be APPROVED or REJECTED")
        if decision == "REJECTED" and not (reason and reason.strip()):
            raise ValueError("a rejection requires a reason")
        latest = self.status(target_id)
        if latest["status"] != "READY_FOR_QC":
            raise ValueError("target is not ready for QC")
        with self.connection:
            self._event(target_id, decision, reviewer, reason=reason)

    def record_failure(
        self, target_id: str, stage: str, operator: str, reason: str
    ) -> None:
        if not stage.strip() or not reason.strip():
            raise ValueError("failure stage and reason are required")
        with self.connection:
            self._event(
                target_id, "FAILED", operator, stage=stage, reason=reason
            )

    def request_retry(
        self, target_id: str, stage: str, operator: str, reason: str
    ) -> None:
        current = self.status(target_id)["status"]
        if current not in {"REJECTED", "FAILED"}:
            raise ValueError("retry is allowed only after rejection or failure")
        if not stage.strip() or not reason.strip():
            raise ValueError("retry stage and reason are required")
        with self.connection:
            self._event(
                target_id,
                "RETRY_REQUESTED",
                operator,
                stage=stage,
                reason=reason,
            )

    def status(self, target_id: str) -> dict[str, Any]:
        target = self._target(target_id)
        event = self.connection.execute(
            """
            SELECT * FROM events
            WHERE target_id = ?
            ORDER BY event_id DESC LIMIT 1
            """,
            (target_id,),
        ).fetchone()
        status = {
            "IMPORTED": "READY_FOR_QC",
            "RETRY_REQUESTED": "RETRY_REQUESTED",
        }.get(event["event_type"], event["event_type"])
        return {
            "target": target_id,
            "status": status,
            "next": {
                "READY_FOR_QC": "REVIEW_PDF",
                "APPROVED": "AWAIT_R3_INCORPORATION",
                "REJECTED": "CORRECT_AND_RETRY",
                "FAILED": "INSPECT_AND_RETRY",
                "RETRY_REQUESTED": f"RERUN_{event['stage']}",
            }[status],
            "review": target["review_path"],
            "event_id": event["event_id"],
        }

    def queue(self) -> list[dict[str, Any]]:
        identifiers = self.connection.execute(
            "SELECT target_id FROM targets ORDER BY target_id"
        ).fetchall()
        return [self.status(row["target_id"]) for row in identifiers]

    def history(self, target_id: str) -> list[dict[str, Any]]:
        self._target(target_id)
        rows = self.connection.execute(
            """
            SELECT event_id, event_type, stage, reviewer, reason,
                   results_sha256, review_sha256, created_at
            FROM events WHERE target_id = ? ORDER BY event_id
            """,
            (target_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    import_parser = commands.add_parser("import")
    import_parser.add_argument("receipt", type=Path)
    queue_parser = commands.add_parser("queue")
    queue_parser.add_argument("--status")
    decision_parser = commands.add_parser("decide")
    decision_parser.add_argument("target")
    decision_parser.add_argument("decision", choices=("APPROVED", "REJECTED"))
    decision_parser.add_argument("--reason")
    failure_parser = commands.add_parser("failure")
    failure_parser.add_argument("target")
    failure_parser.add_argument("stage")
    failure_parser.add_argument("reason")
    retry_parser = commands.add_parser("retry")
    retry_parser.add_argument("target")
    retry_parser.add_argument("stage")
    retry_parser.add_argument("reason")
    history_parser = commands.add_parser("history")
    history_parser.add_argument("target")
    arguments = parser.parse_args()
    operator = getpass.getuser()
    ledger = QCLedger(arguments.database)
    try:
        if arguments.command == "import":
            output = ledger.import_receipt(arguments.receipt, operator)
        elif arguments.command == "queue":
            output = ledger.queue()
            if arguments.status:
                output = [
                    row for row in output if row["status"] == arguments.status
                ]
        elif arguments.command == "decide":
            ledger.decide(
                arguments.target,
                arguments.decision,
                operator,
                arguments.reason,
            )
            output = ledger.status(arguments.target)
        elif arguments.command == "failure":
            ledger.record_failure(
                arguments.target, arguments.stage, operator, arguments.reason
            )
            output = ledger.status(arguments.target)
        elif arguments.command == "retry":
            ledger.request_retry(
                arguments.target, arguments.stage, operator, arguments.reason
            )
            output = ledger.status(arguments.target)
        else:
            output = ledger.history(arguments.target)
        print(json.dumps(output, indent=2, sort_keys=True))
    finally:
        ledger.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
