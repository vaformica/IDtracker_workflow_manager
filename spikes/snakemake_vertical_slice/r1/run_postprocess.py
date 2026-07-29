#!/usr/bin/env python3
"""Run the authoritative processor for one isolated completed R1 session."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

from validate_inputs import canonical_inside, sha256_path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--allowed-root", required=True, type=Path)
    parser.add_argument("--processor-python", required=True, type=Path)
    parser.add_argument("--processor", required=True, type=Path)
    parser.add_argument("--idtracker-receipt", required=True, type=Path)
    parser.add_argument("--target", required=True)
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument("--cell-label", required=True)
    parser.add_argument("--analysis-type", required=True)
    parser.add_argument("--analysis-start-frame", required=True, type=int)
    parser.add_argument("--analysis-timespan-frames", required=True, type=int)
    parser.add_argument("--results", required=True, type=Path)
    parser.add_argument("--review", required=True, type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    arguments = parser.parse_args()
    if arguments.analysis_start_frame <= 0:
        raise ValueError("analysis start must be a positive reviewed frame")
    if arguments.analysis_timespan_frames <= 0:
        raise ValueError("analysis timespan must be positive")

    idtracker_receipt = canonical_inside(
        arguments.idtracker_receipt,
        arguments.allowed_root,
        require_file=True,
    )
    run = json.loads(idtracker_receipt.read_text(encoding="utf-8"))
    session = canonical_inside(
        Path(run["session"]), arguments.allowed_root, require_file=False
    )
    if not session.is_dir():
        raise ValueError(f"IDtracker session is not a directory: {session}")
    trajectory = canonical_inside(
        Path(run["trajectory"]), arguments.allowed_root, require_file=True
    )
    video = canonical_inside(
        arguments.video, arguments.allowed_root, require_file=True
    )
    results = canonical_inside(
        arguments.results, arguments.allowed_root, require_file=False
    )
    review = canonical_inside(
        arguments.review, arguments.allowed_root, require_file=False
    )
    receipt = canonical_inside(
        arguments.receipt, arguments.allowed_root, require_file=False
    )
    results.parent.mkdir(parents=True, exist_ok=True)
    processor_python = arguments.processor_python.resolve(strict=True)
    processor = arguments.processor.resolve(strict=True)
    command = [
        str(processor_python),
        str(processor),
        "--trajectory",
        str(trajectory),
        "--session",
        str(session),
        "--start",
        str(arguments.analysis_start_frame),
        "--window",
        str(arguments.analysis_timespan_frames),
        "--analysis-type",
        arguments.analysis_type,
        "--analysis-start-original-global-frame",
        str(arguments.analysis_start_frame),
        "--analysis-start-source",
        "R1_EXPLICIT_TEST_CONFIGURATION",
        "--analysis-start-adjustment-provenance",
        "No adjustment; isolated architecture test only",
        "--video",
        str(video),
        "--cell-label",
        arguments.cell_label,
        "--qc-record-id",
        arguments.target,
        "--output",
        str(results),
        "--plot-output",
        str(review),
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, check=False
    )
    if completed.returncode:
        raise ValueError(
            "post-processing failed: "
            + (completed.stderr.strip() or "no error detail")
        )
    if not results.is_file() or not results.stat().st_size:
        raise ValueError("post-processing produced no non-empty CSV")
    if not review.is_file() or not review.stat().st_size:
        raise ValueError("post-processing produced no non-empty review PDF")
    receipt.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "target": arguments.target,
                "idtracker_receipt": str(idtracker_receipt),
                "results": str(results),
                "results_sha256": sha256_path(results),
                "review": str(review),
                "review_sha256": sha256_path(review),
                "analysis_start_frame": arguments.analysis_start_frame,
                "analysis_timespan_frames": arguments.analysis_timespan_frames,
                "qc_status": "UNREVIEWED",
                "production_data_incorporated": False,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
