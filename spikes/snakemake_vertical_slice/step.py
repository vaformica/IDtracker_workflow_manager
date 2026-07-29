#!/usr/bin/env python3
"""Write hash-linked receipts for the isolated Snakemake vertical slice."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Any


ALLOWED_STEPS = frozenset({"validate", "idtracker", "postprocess", "approve"})


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_receipt(
    *,
    step: str,
    target: str,
    input_paths: list[Path],
    decision_path: Path | None = None,
) -> dict[str, Any]:
    if step not in ALLOWED_STEPS:
        raise ValueError(f"unsupported spike step: {step}")
    if not target.strip():
        raise ValueError("target must not be empty")
    missing = [str(path) for path in input_paths if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"missing input file(s): {', '.join(missing)}")

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "simulated": True,
        "step": step,
        "target": target,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs": [
            {
                "path": str(path.resolve()),
                "sha256": sha256_path(path),
            }
            for path in input_paths
        ],
    }
    if decision_path is not None:
        decision = json.loads(decision_path.read_text(encoding="utf-8"))
        if decision.get("decision") != "APPROVED":
            raise ValueError("final receipt requires an APPROVED QC decision")
        receipt["qc_decision"] = {
            "path": str(decision_path.resolve()),
            "sha256": sha256_path(decision_path),
            "decision": decision["decision"],
            "operator": decision.get("operator"),
            "reason": decision.get("reason"),
        }
    return receipt


def write_receipt(output_path: Path, receipt: dict[str, Any]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_suffix(f"{output_path.suffix}.tmp")
    temporary_path.write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(output_path)


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=sorted(ALLOWED_STEPS))
    parser.add_argument("--target", required=True)
    parser.add_argument(
        "--input", action="append", dest="inputs", type=Path, default=[]
    )
    parser.add_argument("--decision", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    arguments = parse_arguments(argv)
    if arguments.step == "approve" and arguments.decision is None:
        raise ValueError("approve requires --decision")
    receipt = build_receipt(
        step=arguments.step,
        target=arguments.target,
        input_paths=arguments.inputs,
        decision_path=arguments.decision,
    )
    write_receipt(arguments.output, receipt)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(2)
