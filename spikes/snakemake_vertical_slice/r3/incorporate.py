#!/usr/bin/env python3
"""Preview and confirm incorporation into an isolated copied CSV dataset."""

from __future__ import annotations

import argparse
import csv
import getpass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from datetime import datetime, timezone
from typing import Any


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_inside(path: Path, allowed_root: Path, *, exists: bool) -> Path:
    root = allowed_root.resolve(strict=True)
    resolved = path.resolve(strict=exists)
    if resolved == root or root not in resolved.parents:
        raise ValueError(f"path is outside isolated test root: {resolved}")
    return resolved


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames:
            raise ValueError(f"CSV has no header: {path}")
        return list(reader.fieldnames), list(reader)


def write_csv(
    path: Path, fieldnames: list[str], rows: list[dict[str, str]]
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as destination:
        writer = csv.DictWriter(
            destination, fieldnames=fieldnames, lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def approved_target(database: Path, target_id: str) -> dict[str, Any]:
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    try:
        target = connection.execute(
            "SELECT * FROM targets WHERE target_id = ?", (target_id,)
        ).fetchone()
        if target is None:
            raise ValueError(f"unknown QC target: {target_id}")
        event = connection.execute(
            """
            SELECT * FROM events WHERE target_id = ?
            ORDER BY event_id DESC LIMIT 1
            """,
            (target_id,),
        ).fetchone()
        if event is None or event["event_type"] != "APPROVED":
            raise ValueError("latest QC event is not APPROVED")
        if (
            event["results_sha256"] != target["results_sha256"]
            or event["review_sha256"] != target["review_sha256"]
        ):
            raise ValueError("approval hashes do not match current artifacts")
        return {
            "target_id": target_id,
            "results_path": target["results_path"],
            "results_sha256": target["results_sha256"],
            "review_sha256": target["review_sha256"],
            "approval_event_id": event["event_id"],
            "approved_by": event["reviewer"],
            "approved_at": event["created_at"],
        }
    finally:
        connection.close()


def create_preview(
    *,
    allowed_root: Path,
    qc_database: Path,
    target_id: str,
    dataset: Path,
    output_directory: Path,
) -> dict[str, Any]:
    qc_database = canonical_inside(qc_database, allowed_root, exists=True)
    dataset = canonical_inside(dataset, allowed_root, exists=True)
    output_directory = canonical_inside(
        output_directory, allowed_root, exists=False
    )
    approval = approved_target(qc_database, target_id)
    results = canonical_inside(
        Path(approval["results_path"]), allowed_root, exists=True
    )
    if sha256_path(results) != approval["results_sha256"]:
        raise ValueError("approved results have changed")

    result_fields, result_rows = read_csv(results)
    if "idtracker_animal_id" not in result_fields:
        raise ValueError("results lack idtracker_animal_id")
    animal_ids = [row["idtracker_animal_id"] for row in result_rows]
    if not result_rows or any(not value for value in animal_ids):
        raise ValueError("results contain no complete animal identities")
    if len(animal_ids) != len(set(animal_ids)):
        raise ValueError("results contain duplicate animal identities")

    expected_fields = ["tracking_target_id", *result_fields]
    dataset_fields, dataset_rows = read_csv(dataset)
    if dataset_fields != expected_fields:
        raise ValueError("copied dataset schema does not match approved results")

    proposed_rows = [
        {"tracking_target_id": target_id, **row} for row in result_rows
    ]
    existing_target = [
        row for row in dataset_rows if row["tracking_target_id"] == target_id
    ]
    if existing_target:
        if existing_target == proposed_rows:
            disposition = "ALREADY_PRESENT_IDENTICALLY"
            combined = dataset_rows
        else:
            raise ValueError("conflicting rows already exist for target")
    else:
        disposition = "ADD"
        combined = [*dataset_rows, *proposed_rows]
        combined.sort(
            key=lambda row: (
                row["tracking_target_id"],
                row["idtracker_animal_id"],
            )
        )

    output_directory.mkdir(parents=True, exist_ok=True)
    proposed_dataset = output_directory / "proposed_dataset.csv"
    write_csv(proposed_dataset, expected_fields, combined)
    manifest = {
        "schema_version": 1,
        "target_id": target_id,
        "approval_event_id": approval["approval_event_id"],
        "approved_by": approval["approved_by"],
        "approved_at": approval["approved_at"],
        "results_path": str(results),
        "results_sha256": approval["results_sha256"],
        "review_sha256": approval["review_sha256"],
        "dataset_path": str(dataset),
        "dataset_before_sha256": sha256_path(dataset),
        "proposed_dataset_path": str(proposed_dataset),
        "proposed_dataset_sha256": sha256_path(proposed_dataset),
        "rows_before": len(dataset_rows),
        "rows_added": 0 if disposition.startswith("ALREADY") else len(proposed_rows),
        "rows_after": len(combined),
        "disposition": disposition,
        "proposed_rows_preview": proposed_rows[:5],
        "production_data": False,
    }
    manifest_path = output_directory / "preview.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    manifest["confirmation_token"] = sha256_path(manifest_path)
    return manifest


def confirm_preview(
    *,
    allowed_root: Path,
    preview_path: Path,
    confirmation_token: str,
    operator: str,
) -> dict[str, Any]:
    preview_path = canonical_inside(preview_path, allowed_root, exists=True)
    if sha256_path(preview_path) != confirmation_token:
        raise ValueError("confirmation token does not match preview")
    preview = json.loads(preview_path.read_text(encoding="utf-8"))
    if preview["production_data"] is not False:
        raise ValueError("R3 spike may update only copied test data")
    dataset = canonical_inside(
        Path(preview["dataset_path"]), allowed_root, exists=True
    )
    proposed = canonical_inside(
        Path(preview["proposed_dataset_path"]), allowed_root, exists=True
    )
    if sha256_path(dataset) != preview["dataset_before_sha256"]:
        if (
            sha256_path(dataset) == preview["proposed_dataset_sha256"]
            and preview["disposition"] == "ADD"
        ):
            return _existing_receipt(preview_path.parent, confirmation_token)
        raise ValueError("dataset changed after preview; create a new preview")
    if sha256_path(proposed) != preview["proposed_dataset_sha256"]:
        raise ValueError("proposed dataset changed after preview")

    receipt_path = preview_path.parent / "incorporation_receipt.json"
    if receipt_path.exists():
        return _existing_receipt(preview_path.parent, confirmation_token)
    lock_path = dataset.with_suffix(dataset.suffix + ".lock")
    descriptor: int | None = None
    try:
        descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.write(descriptor, f"{operator}\n".encode())
        dataset.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=dataset.parent, delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(proposed.read_bytes())
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, dataset)
        receipt = {
            **preview,
            "confirmation_token": confirmation_token,
            "confirmed_by": operator,
            "confirmed_at": datetime.now(timezone.utc).isoformat(),
            "dataset_after_sha256": sha256_path(dataset),
            "incorporated": True,
            "production_data": False,
        }
        receipt_path.write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return receipt
    finally:
        if descriptor is not None:
            os.close(descriptor)
            lock_path.unlink(missing_ok=True)


def _existing_receipt(
    output_directory: Path, confirmation_token: str
) -> dict[str, Any]:
    receipt_path = output_directory / "incorporation_receipt.json"
    if not receipt_path.exists():
        raise ValueError("dataset changed but no matching receipt exists")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if receipt["confirmation_token"] != confirmation_token:
        raise ValueError("existing receipt belongs to a different preview")
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--allowed-root", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("preview")
    preview.add_argument("--qc-database", required=True, type=Path)
    preview.add_argument("--target", required=True)
    preview.add_argument("--dataset", required=True, type=Path)
    preview.add_argument("--output-directory", required=True, type=Path)
    confirm = commands.add_parser("confirm")
    confirm.add_argument("--preview", required=True, type=Path)
    confirm.add_argument("--confirmation-token", required=True)
    arguments = parser.parse_args()
    if arguments.command == "preview":
        output = create_preview(
            allowed_root=arguments.allowed_root,
            qc_database=arguments.qc_database,
            target_id=arguments.target,
            dataset=arguments.dataset,
            output_directory=arguments.output_directory,
        )
    else:
        output = confirm_preview(
            allowed_root=arguments.allowed_root,
            preview_path=arguments.preview,
            confirmation_token=arguments.confirmation_token,
            operator=getpass.getuser(),
        )
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
