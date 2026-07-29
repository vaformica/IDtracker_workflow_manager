# Firebird Backend Deployment Bundle

This directory prepares the Stage 3 backend for an SSH-only deployment. It does
not deploy automatically.

## Safety boundary

- Do not run the installer on Firebird without explicit authorization.
- Replace the placeholder video root with administrator-approved roots.
- Confirm the fixed SSH host and the registry filesystem's locking behavior
  before creating real data.
- All workflow users need appropriate shared read/write permissions on the
  registry root. The installer does not change ownership or group membership.
- Mac clients must call the installed command through SSH. They must not mount
  Firebird or open the SQLite file.

## Prepare configuration

Copy `backend.example.json` to a separate deployment-specific file and replace:

```text
/data/labs/vformic1-swat-lab/REPLACE_WITH_APPROVED_VIDEO_ROOT
/data/labs/vformic1-swat-lab/REPLACE_WITH_APPROVED_TOML_INBOX
/data/labs/vformic1-swat-lab/REPLACE_WITH_APPROVED_EXISTING_DATA_ROOT
/data/labs/vformic1-swat-lab/REPLACE_WITH_ADMIN_ADAPTER
```

Use only narrow roots the GUI is allowed to browse or scan. Roots may be added
to both lists when a directory intentionally contains both videos and TOMLs.
`legacy_roots` controls the recursive Stage 7 inventory of old sessions,
trajectories, manifests, videos, and TOMLs. If omitted, existing-data scans are
restricted to the union of `video_roots` and `toml_roots`.
The configured minimum age and unchanged-scan count also gate legacy identity
review and draft creation; merely preserving an old modification timestamp does
not bypass the repeated observation requirement.
The default `minimum_file_age_seconds` is 300 so recently changing Globus files
are not offered as candidates immediately. The default
`required_stable_scans` is 2, so even a transfer that preserves an old
modification time must be observed with the same size and timestamp in two
separate scans before it is offered for review.

`idtracker_scheduler_adapter` is optional until Stage 12 is deployed. When
present it must be an absolute path to an administrator-owned executable. It
receives only a registry-generated manifest and, for status/cancel, the stored
scheduler job ID. It must never accept a client-provided command.

## Preview installation

Run the installer with `--dry-run` first:

```bash
deployment/firebird/install_backend.sh \
  --prefix /absolute/firebird/software/path \
  --source /absolute/path/to/IDtracker_workflow_manager \
  --config /absolute/path/to/backend.json \
  --dry-run
```

The dry run prints intended installation actions and does not create files.

## Installation

After explicit authorization, repeat without `--dry-run`. The installer:

1. creates a dedicated virtual environment;
2. installs this package without third-party dependencies;
3. installs the configuration only when no configuration already exists;
4. runs the backend's read-only prerequisite check.

Add `--with-orchestration` only for an explicitly authorized isolated Stage 12
installation. That option installs Prefect and its dependencies. Without it,
the dependency-free SSH backend is installed as before.

Use `--replace-config` only when intentionally replacing the installed
configuration with the supplied configuration. The isolated Firebird test
helper uses that explicit flag; ordinary production installs leave an existing
configuration untouched.

The read-only check fails when an adapter is configured but is missing,
non-executable, or Prefect is not installed. No adapter should be configured
for the dependency-free installation.

## Stage 12 scheduler adapter

The workflow manager does not hard-code one laboratory IDtracker/SLURM command.
The configured adapter owns that environment-specific boundary:

```text
ADAPTER submit --manifest ABSOLUTE_MANIFEST
ADAPTER status --manifest ABSOLUTE_MANIFEST --scheduler-job-id ID
ADAPTER cancel --manifest ABSOLUTE_MANIFEST --scheduler-job-id ID
```

Submit prints JSON containing `scheduler_job_id`. Status and cancel print JSON
containing `run_state` and an optional `error_message`. The manager appends
stdout/stderr to attempt-specific logs before validating the JSON.

`deployment/testing/fake_idtracker_scheduler_adapter.py` implements this
contract using a state file. It is for the isolated testing registry only and
never launches IDtracker. Before a real adapter is written, verify the exact
IDtracker version on Firebird. The current upstream command is
`idtrackerai --load parameters.toml --track`, but older installed releases use
different terminal syntax.

Local Stage 12 testing found that a separately started Prefect server bound to
`127.0.0.1` was stable, while automatic per-flow ephemeral server startup
timed out. The isolated Firebird design should therefore use one managed
localhost-only Prefect server and set the backend process's `PREFECT_API_URL`
to its `/api` endpoint. Do not bind the service publicly or deploy it outside
the isolated test root without separate authorization.

The backend command accepts one request on standard input and returns one JSON
response on standard output:

```bash
echo '{"protocol_version":1,"request_id":"check","action":"health","parameters":{}}' |
  /absolute/firebird/software/path/venv/bin/idtracker-firebird-backend \
    --config /absolute/firebird/software/path/config/backend.json \
    --request
```

The application-level lock serializes backend registry operations. This does
not by itself prove that an arbitrary network filesystem is safe for SQLite.
Keep all registry access behind this backend, use one fixed Firebird host, and
complete concurrency plus `PRAGMA integrity_check` validation before real lab
deployment.

## Isolated Firebird test setup

For the current lab test account, run this from a Mac checkout after the two
example recordings have been selected:

```bash
deployment/testing/setup_firebird_test.sh --dry-run
deployment/testing/setup_firebird_test.sh
```

The helper uses the existing `firebird` SSH alias and only writes under
`/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing`. It copies
the two fixed source videos only when missing, preserves their originals and
timestamps, copies the 24 canonical TOMLs and a complete fight A1 session,
configures both test directories as legacy scan roots, syncs this repository,
replaces only the isolated test backend configuration, and prints a successful
JSON health response. It never writes to the original `2026_Videos` source
directories.
