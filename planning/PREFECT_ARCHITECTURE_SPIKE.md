# Prefect Architecture Spike

Date: 2026-07-28

## Decision

Prefect is technically suitable for a Firebird-side execution layer. Keep the
SSH JSON backend as the operator boundary and SQLite as the scientific source
of truth.

Proceeding to a real run manager still requires a separate Stage 12. This spike
does not authorize or perform a Firebird installation.

## What Was Tested

Prefect 3.8.0 was installed in an isolated temporary virtual environment. Two
simulated flows were run from this repository:

1. A successful four-step target flow:
   `validate_approved_setup`, `submit_idtracker`, `postprocess`, and
   `await_human_qc`.
2. A deliberately failed `submit_idtracker` step with one configured retry.

The successful flow finished `Completed` and returned one flow-run ID plus one
completed receipt per simulated step.

The failure flow attempted `submit_idtracker` twice, exhausted its retry, and
finished `Failed`. It returned a distinct flow-run ID, the failed step, attempt
counts, and the failure message.

Both receipts explicitly reported:

```text
scientific_registry_mutated = false
raw_files_mutated = false
simulated = true
```

The complete dependency-free repository suite also passed: 78 tests.

## Operational Finding

Direct local flow execution starts a temporary Prefect API server bound to
localhost and stops it when the flow finishes. The sandboxed test could not
bind that localhost port; the same command succeeded when local port binding
was allowed.

For Firebird, Stage 12 should compare:

- a persistent Prefect server and worker bound only to localhost; versus
- temporary local execution for each SSH-triggered flow.

A persistent local service is likely better for monitoring long IDtracker and
post-processing runs, but it must be installed first in the isolated Firebird
testing root and must not listen on a public interface. Operators do not need
the Prefect UI.

## Boundary For Stage 12

- Add authoritative `idtracker_runs` attempt history to SQLite.
- Store Prefect flow-run IDs as execution references.
- Require an explicitly approved current TOML before submission.
- Let Prefect call a narrow Firebird/SLURM adapter; do not let arbitrary client
  parameters become shell commands.
- Reconcile Prefect state into the SQLite attempt record through serialized
  backend mutations.
- Preserve every failure and retry.
- Continue exposing operator actions and status through SSH JSON only.
- Use copied fixtures and the isolated Firebird test registry before any
  production deployment.

## Stage 12 Follow-up

The implemented Stage 12 submission flow was tested with Prefect 3.8.0 against
a temporary localhost-only persistent server. It completed and returned both a
Prefect flow-run ID and the fake scheduler job ID.

During this test, Prefect's automatically managed ephemeral server timed out
twice before the flow began. Starting `prefect server start` explicitly on
`127.0.0.1` and pointing the client at its `/api` endpoint was stable. The
server was stopped after the test.

Therefore the isolated Firebird deployment should use an explicitly managed
localhost-only Prefect server rather than start a new ephemeral server for
each SSH request. This is an operational recommendation from the local test,
not authorization to install or start that service on Firebird.
