# IDtracker Workflow Manager

This repository is the implementation home for a planned SQLite-backed workflow
manager for Basler videos, IDtracker TOMLs, IDtracker runs, post-processing
runs, and human QC decisions.

The purpose is to stop treating filenames and scattered IDtracker session
folders as the source of truth. The central unit will be a stable
`tracking_target_id`: one intended video/cell/analysis target.

## Current status

Stages 0 through 9 established a conservative SSH-only Firebird backend,
recursive inventory, immutable TOML import, still caching, and audit history.
Their tab-and-table Mac interface is now a prototype rather than the intended
daily workflow.

Stage 10 delivered a tested Finder-style browser prototype, but operator
testing showed that persistent folder columns crowd out the actual scientific
work. Stage 11 implements the central-drop redesign: videos and TOMLs arrive
in central Firebird locations, the app recursively inventories them, and a
cross-session **Needs attention** queue shows setup work. The normal workspace
is two-pane—video list plus one large review panel—not a file browser or
administrative tab set.

Operator testing also showed that the custom Tk Mac GUI should not remain the
primary architecture. Stage 11A therefore adds an isolated Prefect proof of
concept for Firebird-side execution state, retries, and failure monitoring.
The scientific SQLite registry remains authoritative and the operator boundary
remains SSH plus versioned JSON; Prefect is optional infrastructure behind that
boundary.

Stage 12 now implements the authoritative IDtracker run manager. It pins every
attempt to one reviewed TOML version, writes an immutable submission manifest,
records Prefect and scheduler identities, preserves append-only state history
and logs, exposes explicit retry/cancel/refresh actions, and adds failures to
the Needs-attention queue. Processing, QC, and data incorporation remain later
stages. No production Firebird adapter or Prefect service has been installed.

Stage 7 adds conservative existing-data inventory and identity review to the
installable SSH-only Mac application. It recursively inventories only
administrator-approved Firebird roots, reads old TOMLs, session metadata,
trajectories, transfer manifests, and sidecars without modifying them, and
produces explicit TOML, orphan-session, and possible-duplicate review records.

The Stage 2 GUI remains a local development prototype. Do **not** use it to
register shared lab data because it opens SQLite and videos locally. No
production shared backend or lab-wide Mac app has been installed. A separate,
isolated Firebird test backend may be deployed only under
`/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing`; it has its
own registry and copied fixtures, not real workflow records.

Implementation must proceed one stage at a time according to
[`planning/STAGE_EXECUTION_PLAN.md`](planning/STAGE_EXECUTION_PLAN.md). The
complete design is in
[`planning/IDTRACKER_WORKFLOW_MANAGER_PLAN.md`](planning/IDTRACKER_WORKFLOW_MANAGER_PLAN.md).

## Authoritative post-processing code

For post-processing behavior, the current best implementation is the latest
code in:

```text
/Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_postprocessing_prototype
```

When this workflow manager reaches post-processing integration, use that repo's
latest `processor.py`, `firebird_gui.py`, `combine_results.py`,
`slurm_worker.py`, `slurm_finalize.py`, `postprocessing_qc.py`, tests, README,
METHODS, and DATA_DICTIONARY as the authoritative reference. Do not resurrect
older post-processing code from `One_script_to_rule_them_all`, old temporary
Codex folders, or earlier CSV/PDF scripts unless it is being used only as
historical context.

The workflow manager may eventually absorb or wrap the latest post-processing
prototype, but until that migration is explicitly implemented and tested, the
standalone prototype is the scientifically preferred post-processing code.

## Requirements

- Python 3.10 or newer
- `make` (optional; the underlying test command can be run directly)

The core Python package has no third-party runtime dependencies. The optional
Stage 11A orchestration spike requires Prefect 3. The retained prototype Mac
app requires Tkinter plus the system `ssh` and `scp` commands. Still generation
in the local prototype requires an external `ffmpeg` executable available on
`PATH`. In the planned shared deployment, ffmpeg runs on Firebird.

## Planned shared deployment

```text
Operator command or future thin client
  -> SSH with each user's Firebird account
  -> Firebird remote backend
  -> authoritative SQLite scientific registry
  -> optional Prefect execution layer
  -> later SLURM, IDtracker, and post-processing adapters
```

All videos remain on Firebird. The Mac app will remotely browse approved video
roots, ask Firebird to generate stills, automatically download and verify the
still PNGs into a disposable local cache, and display them for cell selection.
Target creation and every authoritative database mutation will run on
Firebird. Mac cache paths will never become registry identity.

The backend inventories administrator-approved central Firebird video and TOML
drop locations. Suggestions remain explicitly reviewable and are never
attached or approved automatically. Database IDs, raw directory browsing, and
recovery tools belong behind Advanced/Admin, not in the ordinary workflow.

`orchestration_status` reports whether Prefect is installed on the backend
without starting a flow, starting a server, or writing the registry. No Prefect
service is installed on Firebird by this repository stage.

## Setup

Create and activate a virtual environment from the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --editable .
```

An editable install makes the `src/` package importable while it is under
development.

To run the isolated Prefect spike, install its optional dependency in a test
environment:

```bash
python -m pip install --editable ".[orchestration]"
```

Run a successful simulated flow:

```bash
idtracker-prefect-spike --tracking-target-id target_test_A1
```

Or verify retry and failure visibility:

```bash
idtracker-prefect-spike \
  --tracking-target-id target_test_A1 \
  --fail-step submit_idtracker
```

Both commands are simulations. They do not launch IDtracker, modify raw files,
or update the authoritative registry.

The tested result and Stage 12 boundary are recorded in
[`planning/PREFECT_ARCHITECTURE_SPIKE.md`](planning/PREFECT_ARCHITECTURE_SPIKE.md).

## Run tests

```bash
make test
```

Or run the dependency-free test command directly:

```bash
python3 -m unittest discover -s tests -v
```

The test suite covers package import, schemas, canonical paths, video upserts,
stable IDs, duplicate-safe target creation, discovery scans/events, serialized
access, the JSON protocol, authenticated provenance, remote browsing, ffmpeg
fallback, still hashes, SSH request validation, verified cache downloads,
layout validation, remote target exports, TOML hashing and upload, conservative
matching, immutable registry copies, metadata sidecars, version history,
read-only legacy inventory, exact-metadata draft creation, orphan sessions,
trusted manifest provenance, and possible-duplicate reporting.

## Firebird backend CLI

The installed Firebird command is:

```text
idtracker-firebird-backend
```

It reads one versioned JSON request from standard input and writes one JSON
response. Supported actions through Stage 12 are:

- `health`
- `list_directory`
- `scan_files`
- `list_discoveries`
- `register_video`
- `list_videos`
- `find_session_workspace`
- `list_search_directory`
- `list_session_browser`
- `review_video_setup`
- `generate_review_still`
- `approve_video_setup`
- `unregister_video`
- `void_tracking_targets`
- `restore_tracking_targets`
- `generate_still`
- `get_still_status`
- `export_videos`
- `list_tracking_targets`
- `create_tracking_targets`
- `export_tracking_targets`
- `prepare_toml_upload`
- `inspect_toml`
- `attach_toml`
- `list_toml_versions`
- `orchestration_status`
- `launch_idtracker_run`
- `retry_idtracker_run`
- `list_idtracker_runs`
- `refresh_idtracker_run`
- `cancel_idtracker_run`
- `export_idtracker_runs`
- `scan_existing_data`
- `list_legacy_reviews`
- `export_legacy_review_reports`

Example using a local test configuration:

```bash
echo '{"protocol_version":1,"request_id":"check","action":"health","parameters":{}}' |
  idtracker-firebird-backend \
    --config /absolute/path/to/backend.json \
    --request
```

The backend configuration defines the authoritative registry root, allowed
video roots, TOML discovery roots, ffmpeg executable, optional administrator-
owned IDtracker scheduler adapter, supported video extensions, minimum file
age, and the number of unchanged scans required before a file is stable.

### Stage 10 Finder-style workflow

The normal Mac window is **Browse Firebird**, not the older administrative
tabs. Choose an approved Firebird root, open folders in the next column, then
choose an MP4. The right-hand review panel shows a verified still, an editable
cell draft, and TOMLs whose filenames suggest the selected MP4 and a cell.

Browsing and suggestions are read-only. Check the cells and suggested TOMLs
you approve, then use **Approve setup** once. Firebird records the internal
provenance, preserves an immutable TOML copy, and leaves the raw MP4/TOML in
place. A video is labelled **Ready to run** only when each selected cell has an
approved current TOML.

### Stage 12 IDtracker run manager

`launch_idtracker_run` accepts only a `tracking_target_id`. It refuses a
voided/unregistered target, a missing or unreviewed TOML, a registry TOML with
a changed hash, a duplicate active run, or a target whose earlier attempt was
not handled through explicit retry.

Firebird writes the immutable manifest under:

```text
REGISTRY_ROOT/runs/idtracker/TRACKING_TARGET_ID/IDTRACKER_RUN_ID/
```

The manifest pins the canonical video, cell, analysis, TOML version/hash, log
paths, and output session path. Prefect then calls one fixed executable from
the server-owned `idtracker_scheduler_adapter` configuration. A client cannot
supply an executable, shell fragment, session path, TOML path, or scheduler
job ID.

The adapter contract is:

```text
ADAPTER submit --manifest ABSOLUTE_MANIFEST
ADAPTER status --manifest ABSOLUTE_MANIFEST --scheduler-job-id ID
ADAPTER cancel --manifest ABSOLUTE_MANIFEST --scheduler-job-id ID
```

Every adapter response is one JSON object. Submit returns
`scheduler_job_id`; status/cancel return one of `PREPARING`, `QUEUED`,
`RUNNING`, `COMPLETE`, `FAILED`, `STALLED`, `CANCELLED`, or `NEEDS_RETOML`.
Explicit retry creates a new attempt linked to the old one. Nothing overwrites
the failed attempt.

The real Firebird adapter must use the IDtracker version installed on that
host. Current IDtracker documentation uses
`idtrackerai --load parameters.toml --track`; the manager intentionally does
not assume that Firebird already uses that release or command.

### Daily and Globus discovery

`scan_files` recursively inventories approved Firebird roots. It:

- treats a canonical path absent from SQLite as new inventory regardless of
  creation or modification date;
- discovers supported videos only under configured video roots;
- discovers `.toml` files only under configured TOML roots;
- skips hidden files, symlinks, known partial-transfer suffixes, and files
  younger than `minimum_file_age_seconds`;
- requires `required_stable_scans` unchanged observations before a new,
  changed, or reappeared file becomes reviewable;
- records scan summaries and append-only discovered/changed/missing/reappeared
  events;
- records path-specific scan issues for partial names, too-new/changing files,
  unsafe paths, stat failures, and directory-scan failures;
- hashes TOMLs, while using path/size/modification time for large videos;
- reports candidates without registering videos, attaching TOMLs, or creating
  targets.

Registration marks a discovered video as registered. A TOML discovery remains
unattached until a user inspects and explicitly attaches it. This makes daily
uploads visible without silently changing scientific workflow identity. The
repeated-observation check also protects against transfers that preserve an old
modification timestamp.

Names, sizes, and timestamps are discovery evidence—not authoritative video
identity—and never cause files to be silently merged. Existing-data scanning
can ingest optional trusted transfer-sidecar/Globus-manifest source IDs and
SHA-256 values, but possible moves or duplicates remain explicit review items.

## Mac SSH transport

`SSHTransport` calls the backend through the Mac system `ssh` executable in
batch mode and validates protocol version plus request IDs. Each user connects
with their own Firebird SSH account; the backend derives provenance from the
remote Unix account rather than accepting a typed operator name.

`download_verified_artifact()` downloads a server-returned still with `scp`,
checks its SHA-256 digest, and places it in a disposable local cache. Hash
mismatches remove the partial download.

Local TOML uploads use a backend-prepared, user-scoped Firebird path. The Mac
then asks Firebird to hash the received file and compares that digest to the
local source before enabling attachment.

## Mac remote-intake application

Launch from an editable installation:

```bash
idtracker-workflow-manager-mac
```

On first run, enter the Firebird SSH host or alias, personal SSH username,
absolute backend command, and absolute backend configuration path. **Test and
save** must succeed before browsing or intake is enabled. The saved profile
contains no password or private key.

The app can browse only paths returned by the backend, scan configured roots,
show separate unregistered-video and unattached-TOML queues, label and register
multiple videos, generate stills on Firebird, and display hash-verified cached
PNGs. Clearing the marked Mac cache never sends a delete action to Firebird.
Tables show compact filenames by default while preserving canonical Firebird
paths in application state; every table has live text search plus horizontal
and vertical scrollbars.

After a verified still is displayed, the **Occupied cells** tab provides:

- 20 lab-defined BA cells: A1–A5, B1–B5, C1–C5, and D1–D5;
- 12 lab-defined fight cells: A1–A4, B1–B4, and C1–C4;
- **Check all** and **Uncheck all** controls for either preset;
- manual comma/newline-separated labels for other or unknown layouts;
- existing targets for the selected Firebird video;
- a confirmation showing video, analysis type, and labels before creation;
- counts of newly created versus already-existing targets;
- the canonical Firebird path and SHA-256 of
  `tracking_targets_latest.csv`.

The Mac rechecks its cached still hash and Firebird independently rechecks the
authoritative still hash before target creation. Target requests contain only
the stable `video_id`, explicit labels, and analysis type—never the Mac cache
path.

The **Attach TOMLs** tab accepts one or more local files, recursively finds
visible regular TOMLs in a selected local folder without following symlinks, or
uses the unattached TOML discovery queue on Firebird. Inspection ranks possible
targets by:

1. exact adjacent-sidecar `tracking_target_id`;
2. exact registered video path inside the TOML;
3. exact registered video filename inside the TOML;
4. full stable target token in the TOML filename;
5. cell-label token in the TOML filename.

These are suggestions, never attachment decisions. Filename evidence is
explicitly labeled as fallback evidence, and the user may instead select any
registered target manually. Every attachment requires a confirmation dialog.

The backend recomputes the evidence and hash, copies the TOML to
`tomls/active/<tracking_target_id>/` under the authoritative registry root,
writes an adjacent `.metadata.json` sidecar, and records a new row in
`toml_versions`. Importing the same hash for the same target is idempotent;
changed TOMLs become sequential versions and prior versions remain preserved.
The original local or Firebird TOML is never modified or removed. Schema fields
reserve future template/automatic-generation provenance, but Stage 6 does not
generate TOMLs or launch IDtracker.

## Existing data review

The **Existing data review** tab runs a separate recursive inventory over
`legacy_roots` configured by the Firebird administrator. When `legacy_roots`
is omitted, it is restricted to the already-approved video and TOML intake
roots. The scanner recognizes:

- configured video extensions and TOMLs;
- `run_metadata.json` and `session.json`;
- historical `session_link.txt` and `session_path.txt` pointers;
- supported trajectory names such as `trajectories.npy`,
  `trajectories_wo_gaps.npy`, `trajectories.csv`, and HDF5 equivalents;
- adjacent `.metadata.json` files;
- `globus_manifest.json`, `transfer_manifest.json`, and `*.manifest.json`.

Hidden files, symlinks, partial-transfer names, paths outside approved roots,
and the registry's own output tree are not followed as source data. TOMLs and
small metadata files are hashed; large videos and trajectories are not silently
content-hashed. The same minimum-age and repeated-unchanged-observation rules
apply before files contribute identity review, so a Globus transfer that
preserves an old timestamp is not trusted on its first scan.

Both scalar `video_path` and multiline/list-valued IDtracker keys such as
`video_paths` are supported. An old TOML creates a target only when it contains
an exact registered video path plus explicit cell and analysis metadata. The
resulting target is marked
`DRAFT_NEEDS_HUMAN_CONFIRMATION`. Exact existing target IDs are recorded as
identified without creating a duplicate. Unknown explicit IDs, filename-only
matches, incomplete metadata, and conflicts remain
`NEEDS_HUMAN_IDENTITY_REVIEW`.

Session metadata links only through an exact registered `tracking_target_id` or
an exact registered video-path/cell/analysis combination, and only when both
`session.json` and recognized trajectory output are present. Trajectory
discovery climbs to nearby session metadata and historical session-link files
can join run metadata to the canonical session folder. Trajectory-only,
incomplete, and ambiguous sessions remain unresolved orphan records. A stable
target token found only in a folder path is a suggestion, never an automatic
link.

Trusted manifests may contribute a stable source ID or supplied SHA-256.
Repeated source IDs or checksums across paths create possible-duplicate groups;
they are never automatically merged. Each scan refreshes three Firebird CSV
reports:

- `orphan_sessions.csv`;
- `toml_identity_review_needed.csv`;
- `duplicates_audit.csv`.

SQLite remains authoritative for the inventory and review records. Stage 7
does not attach orphan sessions, approve draft identities, modify discovered
sources, or launch IDtracker.

Build the self-contained app archive from the isolated build environment with:

```bash
venv-mac/bin/python deployment/macos/build_app.py
```

See [`deployment/macos/README.md`](deployment/macos/README.md) for installation,
runtime requirements, signing, and notarization. Local builds are only ad-hoc
signed; they are not Developer ID-signed or notarized.

## Firebird deployment bundle

See [`deployment/firebird/README.md`](deployment/firebird/README.md). The
bundle contains an example configuration, dry-run installer, and safety
instructions. It has not been run on Firebird. Remote installation requires
explicit authorization.

## Local prototype video intake GUI

This section documents the completed Stage 2 prototype for development and
tests. It is not the shared multi-user workflow.

After completing setup, launch:

```bash
idtracker-video-intake
```

Or run directly from the source checkout:

```bash
PYTHONPATH=src python3 -m idtracker_workflow_manager.video_intake
```

Default runtime paths, relative to the directory where the GUI is launched:

```text
idtracker_workflow.sqlite
stills/frame_2000/
exports/videos.csv
```

Use command-line options to change them:

```bash
idtracker-video-intake \
  --database /path/to/idtracker_workflow.sqlite \
  --stills /path/to/stills/frame_2000 \
  --video-export /path/to/exports/videos.csv \
  --ffmpeg /path/to/ffmpeg
```

In the GUI:

1. Enter the operator name.
2. Choose `ba`, `fight`, `other`, or `unknown`.
3. Add one or more videos. Each row retains its assigned type; select rows and
   use **Set type on selected** to change individual assignments.
4. Select **Register and generate stills**.

The table shows each successful still path and actual frame number. Failed
videos remain registered with `still_generation_status = FAILED` and the
ffmpeg error in SQLite so they can be addressed without guessing.

### Still fallback

The still generator applies no scaling filter, so the PNG retains the source
video resolution. It tries:

1. frame 2000;
2. frame 1000;
3. frame 0, representing the first valid frame.

The generated filename contains the actual frame number, and SQLite records
`still_frame_number`, `still_png_path`, `still_created_at`,
`still_generation_status`, and `still_generation_error`. A failed later
attempt does not erase metadata for an earlier successful still.

## Registry core

Initialize a registry and add a video and tracking target:

```python
from idtracker_workflow_manager import (
    create_tracking_target,
    initialize_database,
    upsert_video,
)

database_path = "idtracker_workflow.sqlite"
initialize_database(database_path)

video = upsert_video(
    database_path,
    "/absolute/path/Camera_2_example.mp4",
    video_type="fight",
    video_type_source="manual",
    created_by="researcher-name",
)

target = create_tracking_target(
    database_path,
    video["video_id"],
    "B3",
    "fight",
    created_by="researcher-name",
)
```

`initialize_database()` is idempotent. It creates the `videos` and
`tracking_targets` tables, enables their foreign-key relationship, and applies
safe additive columns needed by the current stage.

### Stable identity and duplicates

- `video_id` is a deterministic UUIDv5 derived from the normalized absolute
  video path. Stage 3 will restrict this to canonical Firebird paths before
  real shared data are registered.
- `tracking_target_id` is a deterministic UUIDv5 derived from `video_id`, the
  uppercased cell label, and the lowercased analysis type.
- SQLite enforces one row per `video_path`.
- SQLite enforces one target per `(video_id, cell_label, analysis_type)`.
- `create_tracking_target()` raises `DuplicateTrackingTargetError` rather than
  silently merging an existing target.

Changing TOML settings or rerunning later workflow stages must not create a new
tracking target. Those attempts will receive their own version/run records in
later implementation stages.

### CSV exports

```python
from idtracker_workflow_manager import (
    export_tracking_targets_csv,
    export_videos_csv,
)

export_videos_csv(database_path, "exports/videos.csv")
export_tracking_targets_csv(
    database_path,
    "exports/tracking_targets.csv",
)
```

Exports include headers even when a table is empty and use deterministic row
ordering. They are human-readable reports; SQLite remains authoritative.

## Repository layout

```text
IDtracker_workflow_manager/
  planning/                         staged design and execution plans
  src/idtracker_workflow_manager/   Python package
  tests/                            focused automated tests
  AGENTS.md                         repository-specific developer constraints
  Makefile                          common developer commands
  pyproject.toml                    package metadata and build configuration
```

Modules and GUI directories described in the long-term plan will be added only
when their implementation stage begins.

## Staged development rules

- Implement only the requested stage; do not pull later-stage features forward.
- Keep SQLite as the source of truth on Firebird. Mac clients use SSH and never
  open it directly. CSV files are exports and reports, not authoritative data.
- Preserve scientific provenance and never silently overwrite history.
- Treat filename-derived identity as provisional rather than authoritative.
- Treat other repositories, including `One_script_to_rule_them_all`, as
  read-only unless a request explicitly says otherwise.
- End each stage with focused tests, a worktree review, documentation updates
  when behavior changes, and a Git commit.
