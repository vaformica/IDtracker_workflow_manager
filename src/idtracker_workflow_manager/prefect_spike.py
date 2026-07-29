"""Isolated Firebird-side Prefect architecture spike.

This module deliberately runs simulated steps only.  It proves that Prefect
can own execution state and retries without giving it authority to mutate the
scientific registry or raw files.
"""

from __future__ import annotations

import argparse
from importlib import metadata, util
import json
from typing import Any, Callable, Sequence


SPIKE_STEPS = (
    "validate_approved_setup",
    "submit_idtracker",
    "postprocess",
    "await_human_qc",
)


def prefect_environment_status(
    *,
    find_spec: Callable[[str], object | None] = util.find_spec,
    version: Callable[[str], str] = metadata.version,
) -> dict[str, Any]:
    """Describe Prefect availability without starting a server or a flow."""

    installed = find_spec("prefect") is not None
    prefect_version: str | None = None
    if installed:
        try:
            prefect_version = version("prefect")
        except metadata.PackageNotFoundError:
            installed = False
    return {
        "engine": "prefect",
        "installed": installed,
        "version": prefect_version,
        "execution_location": "firebird",
        "operator_transport": "ssh_json",
        "scientific_registry": "sqlite_remains_authoritative",
        "prototype_only": True,
    }


def validate_spike_request(
    tracking_target_id: str,
    fail_step: str | None,
) -> tuple[str, str | None]:
    """Validate a simulated flow request before Prefect is imported."""

    normalized_target_id = tracking_target_id.strip()
    if not normalized_target_id:
        raise ValueError("tracking_target_id must not be empty")
    if fail_step is not None and fail_step not in SPIKE_STEPS:
        raise ValueError(
            "fail_step must be one of: " + ", ".join(SPIKE_STEPS)
        )
    return normalized_target_id, fail_step


def run_prefect_spike(
    tracking_target_id: str,
    *,
    fail_step: str | None = None,
) -> dict[str, Any]:
    """Run a simulated target pipeline and return a JSON-safe receipt.

    The flow intentionally performs no file, scheduler, or registry mutation.
    A requested failure is retried once so the spike exercises Prefect's retry
    behavior as well as its state recording.
    """

    target_id, requested_failure = validate_spike_request(
        tracking_target_id, fail_step
    )
    try:
        from prefect import flow, task
    except ImportError as error:
        raise RuntimeError(
            "Prefect is not installed; install the orchestration extra with "
            "'python -m pip install \".[orchestration]\"'"
        ) from error

    attempts: dict[str, int] = {}

    @task(retries=1, retry_delay_seconds=0)
    def simulated_step(step_name: str) -> dict[str, Any]:
        attempts[step_name] = attempts.get(step_name, 0) + 1
        if step_name == requested_failure:
            raise RuntimeError(f"requested simulated failure: {step_name}")
        return {
            "step": step_name,
            "tracking_target_id": target_id,
            "attempt": attempts[step_name],
            "simulated": True,
        }

    @flow(name="idtracker-firebird-architecture-spike", persist_result=False)
    def target_pipeline() -> Sequence[dict[str, Any]]:
        return [simulated_step(step) for step in SPIKE_STEPS]

    state = target_pipeline(return_state=True)
    receipt: dict[str, Any] = {
        "tracking_target_id": target_id,
        "flow_state": state.name,
        "flow_run_id": str(state.state_details.flow_run_id),
        "attempts": dict(sorted(attempts.items())),
        "simulated": True,
        "scientific_registry_mutated": False,
        "raw_files_mutated": False,
    }
    if state.is_completed():
        receipt["steps"] = list(state.result())
    else:
        receipt["failed_step"] = requested_failure
        receipt["message"] = state.message
    return receipt


def run_prefect_submission_flow(
    idtracker_run_id: str,
    submit: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Record one scheduler submission in Prefect without automatic retry.

    Submission is deliberately not retried automatically because an ambiguous
    scheduler response could otherwise create a duplicate scientific run.
    Explicit retries are new authoritative attempts in SQLite.
    """

    try:
        from prefect import flow, task
        from prefect.context import get_run_context
    except ImportError as error:
        raise RuntimeError(
            "Prefect is not installed on Firebird; install the orchestration "
            "extra in the isolated backend environment first"
        ) from error

    flow_identity: dict[str, str] = {}

    @task(retries=0)
    def submit_once() -> dict[str, Any]:
        return submit()

    @flow(name="idtracker-firebird-submit", persist_result=False)
    def submission_flow() -> dict[str, Any]:
        context = get_run_context()
        flow_identity["prefect_flow_run_id"] = str(context.flow_run.id)
        return submit_once()

    state = submission_flow(return_state=True)
    receipt = {
        "prefect_flow_run_id": flow_identity.get("prefect_flow_run_id"),
        "flow_state": state.name,
    }
    if state.is_completed():
        receipt["submission"] = state.result()
    else:
        receipt["error_message"] = state.message
    return receipt


def main(argv: list[str] | None = None) -> int:
    """Run the isolated spike from a Firebird shell."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tracking-target-id",
        default="target_architecture_spike",
        help="Non-empty synthetic target identifier.",
    )
    parser.add_argument("--fail-step", choices=SPIKE_STEPS)
    arguments = parser.parse_args(argv)
    try:
        receipt = run_prefect_spike(
            arguments.tracking_target_id,
            fail_step=arguments.fail_step,
        )
    except (RuntimeError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, sort_keys=True))
        return 1
    print(json.dumps({"ok": True, "receipt": receipt}, sort_keys=True))
    return 0 if receipt["flow_state"] == "Completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
