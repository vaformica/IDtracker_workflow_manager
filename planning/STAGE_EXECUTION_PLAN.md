# IDtracker Workflow Manager Stage Execution Plan

Version: session-workspace revision 2026-07-28

This file breaks the workflow-manager project into small implementation stages
that can be fed to Codex or another coding agent one at a time. The stages are
ordered to reduce risk: first build the registry and local prototype, then put
an SSH-only boundary around Firebird, build the installable Mac client, add
target creation, attach TOMLs, import old data, and finally connect IDtracker,
post-processing, and QC.

Do not try to build all stages in one chat. Each stage should end with tests,
documentation, and a Git commit.

## Ground Rules For Every Stage

- Work only in:

```text
/Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager
```

- Do not modify:

```text
/Users/New/Library/CloudStorage/Dropbox/Projects/One_script_to_rule_them_all
```

- Treat existing repos as read-only references unless explicitly instructed.
- Keep SQLite as the source of truth.
- The authoritative SQLite file and all authoritative workflow files live on
  Firebird and are opened only by Firebird-side code.
- Mac clients use SSH only. They must not require or use a mounted Firebird
  filesystem and must never open the SQLite file directly.
- Store canonical Firebird paths in the registry. Mac cache paths are
  disposable display paths, never scientific identity.
- Serialize Firebird-side database mutations and record the authenticated SSH
  username as provenance.
- CSVs are exports/reports, not the source of truth.
- Preserve all provenance. Never silently overwrite scientific history.
- Keep old-data compatibility in mind, but do not solve all legacy imports in
  Stage 1.
- For post-processing behavior, the authoritative implementation is the latest
  code in
  `/Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_postprocessing_prototype`.
  Later stages should borrow, wrap, or migrate that code. Do not use older
  post-processing scripts from `One_script_to_rule_them_all`, temporary Codex
  folders, or earlier output directories except as historical context.
- Every stage should update README/planning docs if behavior changes.
- Every stage should add focused tests.
- Every stage should end with `git status`, tests, and a commit.

## Stage 0: Repository Bootstrap And Developer Notes

Goal: make the new repo easy to work in repeatedly.

Deliverables:

- Python package skeleton.
- Test runner.
- Basic README sections for setup and staged development.
- `planning/` files retained.
- Optional `AGENTS.md` with repo-specific constraints.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 0 only.

Create a Python package skeleton for the workflow manager, add a simple test
runner, and add repo-specific developer notes. Do not implement the database
schema yet except for placeholders if needed. Update README with setup and
staged-development instructions. Add focused smoke tests that prove the package
imports. Commit the result.
```

## Stage 1: SQLite Registry Core

Goal: create the stable database foundation.

Implementation status: completed in Stage 1. The package now provides the two
registry tables, deterministic IDs, video upserts, duplicate-safe target
creation, full-table CSV exports, and focused tests. GUI, still, and TOML
behavior remain deferred to their later stages.

Deliverables:

- SQLite schema for `videos` and `tracking_targets`.
- Database initialization code.
- Stable ID generation.
- Duplicate target prevention.
- CSV export for videos and tracking targets.
- Tests for schema creation, inserts, duplicate prevention, and export.

Important design rule:

`tracking_target_id` is the central unit. It represents one
video/cell/analysis target.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 1 only: the SQLite registry core.

Requirements:
1. Create database initialization code for videos and tracking_targets tables.
2. Use stable generated IDs for video_id and tracking_target_id.
3. Enforce uniqueness for video_path and for video_id + cell_label + analysis_type.
4. Add Python functions to upsert/import videos and create tracking targets.
5. Add CSV exports for videos and tracking_targets.
6. Add tests for database creation, duplicate target prevention, ID stability, and CSV export.
7. Update README and planning notes.
8. Do not build a GUI yet.
9. Do not implement TOML import yet.
10. Commit the result.
```

## Stage 2: Video Intake And Still Generation GUI

Goal: allow a user to register Basler videos and create PNG stills at frame
2000.

Implementation status: completed in Stage 2. The package now provides a
Tkinter multi-video intake GUI, per-row video types, full-resolution ffmpeg
still generation with frame 2000/1000/0 fallback, recorded success/failure
metadata, and an updated videos CSV export. This is a local prototype only. It
must not be used as the shared multi-user deployment because it opens SQLite
and video paths locally. Stage 3 introduces the SSH-only Firebird boundary.

Deliverables:

- Python GUI for selecting/importing videos.
- Video type selector: BA, fight, other, unknown.
- `ffmpeg` still-frame generation.
- Store still metadata in SQLite.
- Export updated video table.
- Tests for ffmpeg command construction and fallback logic.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 2 only: video intake and still generation.

Requirements:
1. Add a Python GUI that lets the user select one or more video files.
2. Let the user label each video as ba, fight, other, or unknown.
3. Generate a PNG still at frame 2000 using ffmpeg at original resolution.
4. If frame 2000 is unavailable, use a documented fallback and record the actual frame used.
5. Store video and still metadata in SQLite.
6. Show the still path in the GUI; image display is useful but not required for the first pass.
7. Add tests for ffmpeg command construction, still path naming, and database updates.
8. Update README.
9. Commit the result.
```

## Stage 3: SSH Firebird Foundation

Goal: establish the safe remote boundary before any shared lab data are
registered.

Implementation status: completed in Stage 3 after verification and commit. The
package provides the versioned backend CLI, SSH transport, canonical-path
guards, serialized registry operations, hashed still metadata, verified
artifact caching, and auditable video/TOML discovery. Nothing is installed on
Firebird by this stage.

Architecture:

```text
Mac client
  -> SSH with the user's Firebird account
  -> versioned Firebird remote command
  -> authoritative SQLite and files on Firebird
```

Deliverables:

- Canonical Firebird-path normalization and stable IDs that never depend on a
  Mac path or mount point.
- Versioned JSON request/response protocol.
- Firebird-side command for health checks, allowed-root browsing, video
  registration, still generation/status, video listing, and exports.
- Configured video and TOML discovery roots for daily/Globus uploads.
- Remote scan/list actions that inventory new, changed, missing, and reappeared
  files without registering, attaching, or modifying them.
- Repeated unchanged observations before new, changed, or reappeared files
  become reviewable, including transfers that preserve old timestamps.
- Append-only discovery events plus scan summaries; ignore hidden, symlink,
  partial-transfer, and too-new files.
- Mac-side SSH command transport with timeouts and structured errors.
- Server-side ffmpeg execution.
- SHA-256 hashes for generated stills.
- Automatic SFTP/SCP still download into a disposable Mac cache, followed by
  hash verification.
- Authenticated SSH username provenance.
- Serialized Firebird-side database mutations.
- Reproducible Firebird backend installation bundle and a dry-run deployment
  check. Do not install it on Firebird without explicit user authorization.
- Deployment/configuration notes, including a required check that the chosen
  Firebird host/database directory safely supports the selected SQLite writer
  design.
- Tests with local fixtures and a fake SSH transport; no real Firebird writes.

Important boundaries:

- Do not build the cell-selection GUI yet.
- Do not mount Firebird.
- Do not download source videos to the Mac.
- Do not accept arbitrary remote filesystem roots from a client.
- Do not deploy to or mutate Firebird during automated tests.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 3 only: the SSH Firebird foundation.

Requirements:
1. Macs must use SSH only and must never mount Firebird or open SQLite directly.
2. Add a versioned JSON Firebird remote command and a Mac SSH transport.
3. Store and hash identities from canonical Firebird paths only.
4. Restrict remote browsing to configured lab video roots.
5. Add approved video/TOML discovery roots and remote scan/list actions for daily or Globus uploads.
6. Keep discovery separate from video registration, TOML attachment, and target creation.
7. Ignore hidden, symlink, partial-transfer, and configurable too-new files; record new/changed/missing events.
8. Run ffmpeg on Firebird, store stills there, and return metadata plus SHA-256.
9. Automatically download stills to a disposable Mac cache and verify hashes.
10. Derive mutation provenance from the authenticated Firebird user.
11. Serialize SQLite mutations through one tested writer mechanism.
12. Add local fixture/fake-SSH tests; do not touch real Firebird data.
13. Prepare a reproducible Firebird installation bundle and dry-run check, but
    do not install it remotely without explicit authorization.
14. Do not implement cell selection, target creation UI, or TOML import.
15. Update docs and commit the result.
```

## Stage 4: Installable Mac Remote Intake And Still Viewer

Goal: turn the remote foundation into an installable Mac application that can
browse Firebird videos and display downloaded stills.

Implementation status: completed in Stage 4 after verification and commit. The
bundle is self-contained and ad-hoc signed, but is not Developer ID-signed or
notarized and has not been installed on a lab Mac or connected to Firebird.

Deliverables:

- Installable Mac `.app` build, with signing/notarization requirements
  documented; do not claim it is signed without the required Apple credentials.
- First-run SSH host/user/configuration screen.
- Connection and remote-version checks.
- Remote browser limited to allowed Firebird video roots.
- **Scan for new files** action and separate queues for unregistered videos and
  unattached TOMLs discovered after daily/Globus uploads.
- Multi-video selection and per-video `ba`, `fight`, `other`, or `unknown`
  labeling.
- Remote video registration and remote still-generation actions.
- Automatic verified still download and in-app image display.
- Cache refresh and clear actions that cannot delete Firebird artifacts.
- Clear offline, permission, ffmpeg, and protocol-mismatch errors.
- Tests for GUI-independent workflows, cache behavior, and installer build.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 4 only: the installable Mac remote intake and still viewer.

Requirements:
1. Build the Mac GUI on the Stage 3 SSH transport; never open Firebird paths locally.
2. Let users configure and test their Firebird SSH connection.
3. Browse only server-approved video roots.
4. Add Scan for new files and display separate unregistered-video and unattached-TOML queues.
5. Do not auto-register or auto-attach discoveries.
6. Register and label multiple remote videos.
7. Generate stills remotely, download them automatically, verify their hashes, and display them.
8. Treat the local cache as disposable and keep authoritative Firebird paths visible.
9. Produce an installable Mac application artifact and document installation.
10. Do not add occupied-cell selection or target creation yet.
11. Add tests and commit the result.
```

## Stage 5: Occupied Cell Selection And Remote Target Creation

Goal: create tracking targets from displayed cached stills while keeping every
authoritative mutation on Firebird.

Implementation status: completed in Stage 5 after verification and commit.
The lab supplied the authoritative preset mapping: BA cells are A1–A5 through
D1–D5 (20 total), and fight cells are A1–A4 through C1–C4 (12 total).
The GUI prepopulates those labels, while other/unknown layouts still require
explicit manual labels.

Deliverables:

- In-app display of the verified cached still.
- BA layout preset with possible 20 cells.
- Fight layout preset with possible 12 cells.
- Checklist/manual labels for other or unknown layouts.
- Existing-target display for the selected remote video.
- Remote duplicate-safe target creation through SSH.
- Remote `tracking_targets_latest.csv` export.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 5 only: occupied-cell selection and remote target creation.

Requirements:
1. Display the hash-verified cached still while retaining its authoritative Firebird path.
2. Provide BA 20-cell and Fight 12-cell presets plus manual other/unknown labels.
3. Submit selected cells through SSH and create tracking targets on Firebird.
4. Never store Mac cache paths as video/still identity.
5. Prevent duplicates and show existing targets clearly.
6. Export tracking_targets_latest.csv on Firebird.
7. Add tests using fake SSH; do not touch real Firebird data.
8. Do not implement TOML import yet.
9. Commit the result.
```

## Stage 6: TOML Import And Manual Attach

Goal: attach segmentation-app TOMLs to known tracking targets without requiring
the segmentation app to know about the workflow manager.

Implementation status: completed in Stage 6 after verification and commit.
Suggestions are ranked evidence only; the Mac user must explicitly confirm the
target before the Firebird backend creates an authoritative version.

Deliverables:

- Mac TOML file/folder upload through SSH and/or remote Firebird TOML browsing.
- Match suggestions using safe evidence hierarchy.
- Manual attach screen.
- Authoritative Firebird registry copy of TOML.
- Sidecar metadata JSON.
- `toml_versions` table.
- Tests for TOML hashing, sidecar writing, version increments, and manual attach.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 6 only: TOML import and attach.

Requirements:
1. Add toml_versions table.
2. Upload one Mac TOML or folder through SSH, or select TOMLs already on Firebird.
3. Suggest target matches using this priority: existing sidecar tracking_target_id, video path inside TOML, video filename inside TOML, target token in filename, cell label in filename, then manual attach.
4. Treat filename parsing as fallback evidence only.
5. Let the user manually attach a TOML to a target when confidence is low.
6. Perform attachment and copying on Firebird; never write SQLite from the Mac.
7. Write sidecar metadata JSON with tracking_target_id, video, cell, analysis_type, toml_hash, original_toml_path, created/imported timestamps.
8. Store TOML version history in SQLite.
9. Leave room for future automated TOML creation fields, but do not implement automated TOML generation.
10. Add tests and update docs.
11. Commit the result.
```

## Stage 7: Existing Data Import And Orphan Discovery

Goal: bootstrap the registry from old videos, TOMLs, and session folders.

Implementation status: completed in Stage 7 after verification and commit.
Source scanning is read-only. Exact registered-video, cell, and analysis
metadata may create an explicitly marked draft target; filename-only,
conflicting, orphaned, or duplicate identity remains human review work.

Deliverables:

- Read-only recursive scanner for Firebird roots.
- Discover videos, TOMLs, `run_metadata.json`, `session.json`, trajectories.
- Draft targets from old TOMLs.
- Ingest trusted transfer sidecars or Globus manifests when available.
- Reconcile against registry provenance/checksums and report possible
  moves/duplicates for review.
- Orphan session report.
- Human identity review report.
- No silent guessing.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 7 only: existing data import and orphan discovery.

Requirements:
1. Execute read-only scanning on Firebird for administrator-approved roots.
2. Discover videos, TOMLs, run_metadata.json, session.json, and supported trajectory files.
3. Use existing metadata and sidecars when available.
4. Ingest trusted Globus/transfer manifests with stable source IDs or supplied checksums when available.
5. Reconcile paths against registry provenance and hashes; report possible moves or duplicates instead of merging automatically.
6. Never use filename, size, creation time, or modification time alone as authoritative identity.
7. Use filename parsing only as draft evidence.
8. Create draft targets only when identity is clear; otherwise write identity-review rows.
9. Add orphan session tracking for sessions that cannot be attached to a target.
10. Export orphan_sessions.csv and toml_identity_review_needed.csv.
11. Add tests using local fixture directories and fake SSH.
12. Do not launch IDtracker.
13. Commit the result.
```

## Stage 8: Session Finder And Daily Workspace

Goal: make the normal daily workflow simple: find a video, register it when
appropriate, see its targets and TOMLs together, and then choose the next
explicit action.

Implementation status: completed. This replaces the former Stage 8 run
manager because the current multi-tab interface exposed specialist actions
before it offered a clear daily starting point.

Deliverables:

- A primary Mac “Find session” workspace with day, act, type, and optional
  filename-text filters.
- Read-only candidate results that combine registered videos with stable,
  unregistered discoveries. Every result states whether its type/match is
  registered metadata or provisional filename evidence.
- A compact visual relationship view for a selected registered video:
  video -> tracking targets -> attached TOML versions, plus separately labelled
  unattached TOMLs that merely match the search text.
- Explicit handoffs to registration and the occupied-cell/still workflow.
- No automatic registration, TOML attachment, target creation, or filename
  identity decision.
- Focused tests, documentation, and a Git commit.

## Stage 9: Target Correction And Still Review Performance

Goal: make the routine session workflow visual and fast, while letting
operators correct mistaken video or target selections without erasing history.

Implementation status: completed.

Deliverables:

- Replace the separate “New files” queue with a primary nested session tree:
  MP4 -> occupied-cell targets -> attached or proposed TOMLs. Discovery scan is
  a refresh action within this workspace, not a separate operator workflow.
- Let operators paste an approved Firebird data folder or navigate it in a
  Firebird-directory chooser; scope the session search to that folder without
  allowing arbitrary server paths.
- Confirm a suggested TOML directly beneath its proposed cell in that tree;
  keep the raw-source/hash/manual-override interface out of normal navigation.
- Reuse a verified existing still before requesting ffmpeg; show generation
  state and offer a deliberate regenerate action.
- A small preview suitable for rapid cell review, while retaining an explicit
  full-resolution refresh when needed.
- Append-only target status history and a reasoned VOID/RESTORE workflow.
  Never hard-delete a target; block or clearly warn when downstream runs or
  decisions exist.
- Workspace-first controls for occupied-cell selection and correction.
- Append-only video registration history and a reasoned UNREGISTER workflow for
  unused videos only. Raw MP4s remain untouched and videos with targets cannot
  be unregistered.
- Tests, documentation, and a Git commit.

## Stage 10: Finder-Style Session Browser And Setup Approval

Goal: replace the normal tab-and-table workflow with a Finder-style column
browser. A lab member should begin with Firebird folders and videos, not with
database terminology such as “registered video” or “tracking target.”

Implementation status: completed as a backend/UI prototype, then superseded
after hands-on operator testing. Its SSH-only browsing, still cache, TOML
provenance, and reviewed-setup backend remain reusable. Its four persistent
columns are not the intended daily interface. Stage 11 replaces them with the
central-drop pipeline queue and a two-pane session workspace.

Normal operator flow:

```text
Approved Firebird root -> folder/session -> MP4 -> still + cell/TOML review
                                                -> approve setup once
```

Deliverables:

- A four-column browser that uses SSH-backed, administrator-approved paths
  only: Firebird root, subfolder/session, MP4 list, and selected-video review.
  It must recursively inventory paths behind the scenes while presenting a
  comprehensible virtual folder hierarchy.
- MP4 rows that use only operator-facing states: `Needs review`, `Setup
  incomplete`, `Ready to run`, `Running`, `Failed`, `Ready for QC`, and
  `Approved`. Do not make “registered” a normal user task or primary label.
- A selected-video review panel containing a verified still, type/layout,
  occupied-cell grid, a TOML status for every selected cell, and a distinct
  unmatched-TOML list. Generate a still only after the video is selected and
  reuse its verified cache thereafter.
- Read-only suggestions for cell occupancy and TOML-to-cell matches. Display
  the evidence and confidence; never infer or attach a match silently.
- A local draft with one `Approve setup` action. That action may create the
  internal video/target records required for provenance, but the user sees one
  reviewed setup decision. It must reject duplicate/contradictory changes,
  preserve target/TOML history, and leave raw sources untouched.
- A clear completion summary such as `12 selected cells; 10 approved TOMLs; 2
  TOMLs missing`. The video becomes `Ready to run` only when its required setup
  is complete.
- Remove the existing intake, target, raw TOML, and legacy-review tabs from the
  normal path. Retain their backend/audit capabilities behind a clearly marked
  Advanced/Admin entry point only when needed.
- Focused backend/client tests using the isolated Firebird fixture, updated
  documentation, and a Git commit.

Non-goals:

- Do not launch IDtracker in this stage.
- Do not move, rename, rewrite, or require a mounted Firebird raw file.
- Do not automatically approve suggestions based on names, dates, or paths.

## Stage 11: Central-Drop Pipeline Queue And Session Workspace

Goal: build the actual everyday interface around one central incoming video
location and one central TOML location. It must show where every video × cell
is in the pipeline and make the next human action obvious.

Implementation status: completed. The central-drop queue and two-pane review
workspace replace the normal four-column screen. IDtracker execution and later
failure states remain deferred to Stage 12.

Deliverables:

- A read-only, recursive inventory of administrator-approved central video and
  TOML drop locations. Do not require lab members to pre-sort files into
  folders. Present virtual day/session groups from explicit metadata or
  filename evidence, and visibly label uncertain groupings.
- A normal home screen called **Needs attention**. It is a searchable,
  scrollable cross-session queue for: newly found videos, cells needing
  selection, cells missing TOMLs, suggested TOMLs awaiting approval, failed or
  incomplete runs/processes, outputs ready for QC, QC rerun requests, and
  approved output awaiting data incorporation. No database vocabulary in the
  normal queue.
- A two-pane **Session workspace** opened from a queue item: left, a compact
  searchable video list for the virtual session; right, one selected video.
  The right panel contains a large still with a full-screen control, a physical
  BA/fight cell grid, check-all/uncheck-all controls, TOMLs grouped by cell,
  and a fixed bottom `Save setup` / `Save and next video` action. It must fit a
  normal Mac laptop screen without a hidden primary action.
- Responsive loading: selecting an MP4 must immediately update its text/state.
  Still generation/download and deep TOML inspection run without freezing the
  Tk interface and report their progress/errors visibly.
- Recursive TOML suggestions for the selected video. Prefer exact video path
  or video filename inside TOML content; use matching filename/cell tokens only
  as clearly provisional fallback. Never attach automatically.
- One audited setup-save operation that records selected cells and explicitly
  approved TOML matches without moving or editing raw inputs. It must retain
  earlier TOML/target history and surface setup completeness plainly.
- A small clearly labelled Advanced/Admin entry point, but no ordinary tabs for
  raw registry records, target IDs, or manual recovery operations.
- Tests for central-drop inventory, virtual grouping uncertainty, pipeline
  queue classification, non-blocking client loading, exact/provisional TOML
  evidence, and explicit setup approval; documentation and a Git commit.

Non-goals:

- Do not launch IDtracker yet.
- Do not infer a biological identity or approve a TOML association solely from
  a name, date, path, or folder.
- Do not automatically paste outputs into the analysis data file.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 11 only: central-drop pipeline queue and session workspace.

Requirements:
1. Treat approved central Firebird drop locations as the starting point; do not
   require a person to choose or maintain daily folders.
2. Build a cross-session needs-attention queue and a compact two-pane session
   workspace, not persistent Finder columns or a tab collection.
3. Show one selected video at a time with a large/full-screen still, physical
   cell grid, TOML status grouped by cell, check-all/uncheck-all, and a fixed
   visible save/next action.
4. Search TOMLs recursively and rank exact TOML content references above
   filename-only evidence; require explicit human approval for every match.
5. Keep all remote work asynchronous from the Tk event loop so selecting an
   MP4 does not beachball the app.
6. Preserve raw files, immutable TOML versions, target history, SSH-only
   access, and authenticated-user provenance.
7. Do not launch IDtracker, run Python processing, approve QC, or write the
   analysis data file in this stage.
8. Add focused tests, update documentation, and commit the result.
```

## Stage 11A: Firebird-Side Prefect Architecture Spike

Goal: determine whether Prefect can provide execution state, retries, and
failure monitoring without exposing a web service to operators or giving up
the stable scientific registry.

Implementation status: completed as an isolated, simulated proof of concept.
The optional Prefect flow runs on the machine where the backend is installed,
while the normal operator boundary remains SSH plus versioned JSON. It does
not submit IDtracker, mutate the scientific registry, or touch raw files.

```text
operator
  -> SSH JSON backend
  -> authoritative SQLite scientific registry on Firebird
  -> optional Prefect orchestration on Firebird
  -> later SLURM/IDtracker/post-processing adapters
```

The Tk Mac GUI is no longer the intended primary workflow. Existing GUI code
is retained temporarily as a prototype and recovery reference; deleting or
packaging it is not part of this spike.

Deliverables:

- Optional `orchestration` dependency group rather than a mandatory dependency.
- A simulated Prefect flow with the intended high-level execution boundaries.
- One retry for a deliberately failed simulated step.
- A JSON receipt containing flow state, flow-run identity, and attempt counts.
- An SSH/backend `orchestration_status` operation that does not start Prefect
  or mutate the registry.
- Tests that remain runnable without Prefect installed.
- Isolated execution of successful and deliberately failed/retried flows.

Prefect is an execution ledger, not the authority for video/cell/TOML
scientific identity. Operators do not need the Prefect UI. No Prefect server
or worker may be installed on Firebird without separate explicit deployment
authorization.

## Stage 12: Prefect-Backed IDtracker Run Manager And Run-Failure Tracking

Goal: if Stage 11A succeeds, launch and track IDtracker runs for cells whose
setup was explicitly approved in Stage 11, using Prefect on Firebird for
execution state and retries while keeping SQLite authoritative for scientific
identity and attempt history.

Implementation status: completed locally with an optional Prefect submission
flow, authoritative SQLite attempt/state history, immutable manifests, a
server-owned scheduler adapter contract, explicit retry/cancel/refresh
operations, Needs-attention reporting, CSV export, and dependency-free fake
scheduler tests. No real IDtracker job was submitted and no Prefect service or
adapter was installed on Firebird. Isolated Firebird deployment/testing
requires separate authorization.

Deliverables:

- `idtracker_runs` table with attempt history, Prefect flow-run identity, exact
  TOML version, session path,
  timestamps, scheduler/process state, log/error references, and retry links.
- Firebird-side launch/retry actions only for approved current TOMLs; no Mac
  direct run or mounted filesystem.
- Run state transitions that feed the Needs-attention queue: queued, running,
  complete, failed, stalled, cancelled, and needs re-TOML.
- Duplicate/rerun safeguards and a clear intervention/retry action. Never hide
  a previous failed attempt.
- Tests, reports, documentation, and a Git commit.

## Stage 13: Post-processing Integration And Failure Tracking

Goal: attach post-processing attempts to IDtracker runs and produce review
artifacts.

Deliverables:

- `postprocessing_runs` table.
- Use selected `idtracker_run_id`.
- Integrate existing SLURM post-processing from the latest authoritative
  `IDtracker_postprocessing_prototype`.
- Produce CSV/PDF review artifacts.
- Download only requested review artifacts to a verified disposable Mac cache.
- Store settings hash.
- Do not write final statistical data yet.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 13 only: post-processing integration.

Requirements:
1. Add postprocessing_runs table.
2. Borrow carefully from the latest authoritative IDtracker_postprocessing_prototype for SLURM processing, start handling, jump audit, PDF generation, verified local-cache download, rapid post-processing QC behavior, and approved/rerun report semantics.
3. Every post-processing run must link to tracking_target_id and idtracker_run_id.
4. Store settings and settings hash.
5. Outputs are review artifacts only, not final approved data.
6. Add tests for registry linking and output-record creation.
7. Commit the result.
```

## Stage 14: QC Review, Data Incorporation, And Final Approved Export

Goal: approve only human-reviewed post-processing outputs and write final data.

Deliverables:

- `review_rounds` table.
- `qc_decisions` table.
- Explicit review rounds that allow every eligible imported session, including
  previously approved or rejected sessions, to receive a completely new human
  review without erasing earlier decisions.
- Mac rapid PDF review GUI using SSH-backed decisions.
- Hash-verified cached PDF opening.
- Approval/rerun/exclude decisions.
- Final approved CSV export.
- Approved PDF copy folder.

Suggested prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Implement Stage 14 only: QC review rounds, data incorporation, and final approved export.

Requirements:
1. Add review_rounds and append-only qc_decisions tables.
2. Let the user start a completely new review round containing every eligible imported session, including sessions approved, rejected, or excluded previously.
3. Preserve all earlier decisions and identify every decision by review_round_id.
4. Add rapid PDF review GUI: Start rapid review, space opens PDF, A approves, R chooses rerun type or reason, then next PDF opens.
5. QC choices must include APPROVED, RERUN_IDTRACKER, RERUN_POSTPROCESSING, NEEDS_START_TIME, EXCLUDE_FROM_ANALYSIS, RETURN_TO_UNREVIEWED.
6. Final statistical data is exported only from the explicitly selected completed review round and its latest APPROVED decisions.
7. Export approved_final_analysis.csv, approved_manifest.csv, and approved_pdfs/.
8. Add an explicit data-incorporation record linking approved output, target,
   operator, timestamp, and destination analysis-data release/file version;
   never paste or overwrite analysis data silently.
9. Export needs_idtracker_rerun.csv, needs_postprocessing_rerun.csv, needs_start_time.csv, and excluded_from_analysis.csv.
10. Add tests for review-round scope, decision history, approved export selection, and incorporation provenance.
11. Commit the result.
```

## Stage 15: Optional Future Automated TOML Creation

Do not implement this until the manual registry/TOML workflow is stable.

Possible later work:

- TOML templates by video type and cell layout.
- Draft ROI generation from known grid geometry.
- Copy settings from similar prior cells.
- Batch-create draft TOMLs for selected occupied cells.
- Require manual review before automated TOMLs are eligible for IDtracker.

Suggested future prompt:

```text
Work in /Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager.

Design automated TOML creation as an optional assistant, not as the source of truth.

Requirements:
1. Use existing registered videos and tracking targets.
2. Generate draft TOMLs only from explicit templates or reviewed prior examples.
3. Mark generated TOMLs as auto_generated_unreviewed.
4. Do not allow IDtracker launch from an auto-generated TOML until it is manually reviewed or explicitly approved.
5. Preserve template provenance and script version.
6. Add tests and documentation.
```

## Recommended Chat Strategy

Use a new chat for implementation once ready.

Stages 0 through 12 are complete locally. The earlier normal GUI is
superseded; Stage 13 is the next implementation unit. Stage 12 still requires
an explicitly authorized isolated Firebird deployment before it can submit a
real lab IDtracker job.
Point Codex to:

```text
/Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager/planning/IDTRACKER_WORKFLOW_MANAGER_PLAN.md
/Users/New/Library/CloudStorage/Dropbox/Projects/Coding_Repositories/IDtracker_workflow_manager/planning/STAGE_EXECUTION_PLAN.md
```

Then ask for one stage at a time.
