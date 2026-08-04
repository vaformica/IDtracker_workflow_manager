# Architecture Reset: Snakemake Vertical-Slice Spike

Date: 2026-07-28

## Decision Being Tested

Pause new GUI and production-pipeline stages. Before replacing Prefect, SQLite,
or the SSH boundary, test one complete file dependency chain in isolation:

```text
video + approved cell TOML
  -> IDtracker attempt
  -> post-processing attempt
  -> human QC decision
  -> approved-record receipt
```

This spike is intentionally separate from the production implementation. It
does not open the Firebird registry, submit SLURM jobs, modify raw inputs, or
call the authoritative post-processing repository.

## Reset Stage R0: Dependency-Graph Proof

Goal: determine whether Snakemake makes one end-to-end target easier to
understand, execute, resume, and inspect than the current custom execution
layer.

Deliverables:

- one small `Snakefile`;
- one video/cell target using copied fake inputs;
- immutable JSON receipts for validation, IDtracker simulation,
  post-processing simulation, and final QC approval;
- hashes linking every receipt to its inputs;
- failure when the human QC decision is absent or is not `APPROVED`;
- an optional integration test that runs when Snakemake is installed;
- dependency-free unit tests for the receipt writer;
- no production integration and no changes to raw scientific files.

Success criteria:

1. A clean run creates the final approved receipt with one command.
2. Re-running without changed inputs performs no work.
3. Removing a downstream receipt reruns only the required downstream rule.
4. A changed TOML invalidates the dependent IDtracker and later receipts.
5. A rejected QC decision cannot create an approved receipt.
6. The spike remains substantially smaller than the current run-manager layer.

After R0, choose explicitly among:

- adopt Snakemake for execution while retaining a minimal SQLite scientific
  approval ledger;
- retain Prefect if it demonstrates a concrete advantage in a comparable
  vertical slice;
- stop and revise the workflow contract if neither produces a clear,
  operator-testable path.

Stages 14 and later are paused until this decision is recorded. Existing code
is preserved as reference and is not silently migrated or deleted.

## R0 Result

Status: successful isolated proof; not production adoption.

The spike was executed in a disposable macOS virtual environment with
Snakemake 7.32.4 and PuLP 2.7.0. It demonstrated:

- a first run of validation, simulated IDtracker, simulated post-processing,
  and explicit QC approval;
- an immediate second run with `Nothing to be done`;
- downstream-only recovery after deleting the simulated post-processing and
  final receipts; validation and IDtracker did not rerun;
- rejection of any final receipt whose QC decision is not explicitly
  `APPROVED`;
- hash-linked receipts without modifying the fake video or TOML.

The Mac's default Python 3.10 resolver did not offer current Snakemake 9.x.
Snakemake 7 also installed an incompatible PuLP 3 release until PuLP was
explicitly pinned to 2.7.0. This was contained in `/private/tmp`, but it means
the production toolchain needs an explicit, tested Firebird environment.

Conclusion: Snakemake is promising enough for a second isolated stage. It has
not yet earned replacement of Prefect or the SQLite scientific ledger.

## Reset Stage R1: One Copied Real Target

Use one copied test video, one copied real TOML, and the isolated Firebird test
area to replace the simulated IDtracker and post-processing rules with narrow
adapters. Preserve the existing SQLite IDs and human approval records, but do
not use the current Prefect run manager. Success requires one real test target
to reach a reviewable post-processing artifact with no production writes.

### R1 Result

Status: successful isolated real-target run on 2026-07-29.

- Firebird used Snakemake 9.23.1 with the SLURM executor plugin in an isolated
  virtual environment under the test root.
- IDtracker.ai 6.0.10 ran copied fight target A1 as SLURM job `857250`, using
  the copied video path and an explicitly isolated output directory.
- IDtracker completed 8,976 tracked frames in 18 episodes, produced H5, NPY,
  and CSV trajectories, and reported an estimated accuracy of 100%. This is
  diagnostic output, not human scientific approval.
- IDtracker returned code 1 after writing a validated complete session. The R1
  adapter preserved that return code and accepted the session only after
  finding exactly one `session.json` and one recognized trajectory.
- Snakemake then submitted post-processing job `857262`, using the isolated
  copy of the authoritative prototype and explicit analysis start frame 24.
- The processor produced a 10,430-byte CSV with two fight-animal rows and a
  668,140-byte review PDF. The receipt records `qc_status=UNREVIEWED` and
  `production_data_incorporated=false`.
- SHA-256 comparison confirmed that copied video and TOML inputs matched their
  production sources after the run. All workflow outputs remained beneath the
  isolated test root.
- An immediate second Snakemake invocation reported `Nothing to be done`.

Conclusion: R1 succeeded. Snakemake has now demonstrated real SLURM dependency
execution and no-op resumption for one copied target. The review PDF still
requires human inspection; no QC approval or final-data incorporation occurred.

## Reset Stage R2: Human QC and Recovery

Goal: make the successful vertical slice reviewable and recoverable without
reintroducing a large custom orchestration system.

Deliverables:

- a small Firebird-side SQLite QC ledger and JSON CLI;
- hash-verified import of completed post-processing receipts;
- a concise queue with one current status and next action per target;
- explicit `APPROVED` or `REJECTED` human decisions;
- authenticated reviewer, timestamp, reason, and exact reviewed artifact hashes;
- append-only failure and retry history;
- retries that name the failed stage without erasing earlier attempts;
- no production-data incorporation.

Success criteria:

1. Changed or missing review artifacts cannot be imported.
2. Importing the same receipt twice is idempotent.
3. Rejection requires an explanation.
4. Retry is possible only after a recorded rejection or failure.
5. Approval stops at `AWAIT_R3_INCORPORATION`.
6. Every event retains the exact CSV and PDF hashes under review.

### R2 Result

Status: implemented and exercised against the isolated R1 receipt on
2026-07-29.

- The R1 CSV and PDF hashes were revalidated during import on Firebird.
- Importing the identical receipt twice created one target and one event.
- The queue reported `READY_FOR_QC` with next action `REVIEW_PDF`.
- The importing operator was derived as authenticated SSH user
  `vformic1-swat`.
- No approval or rejection was recorded during implementation.
- A corrected artifact set is accepted only after an explicit retry request;
  its new import begins a new review cycle while retaining earlier event hashes.

## Reset Stage R3: Controlled Scientific-Data Incorporation

R3 is planned for reference only and is not part of R2 implementation.

Goal: incorporate only explicitly approved records into the authoritative
scientific dataset through a separate, auditable action.

Planned safeguards:

- accept only the latest `APPROVED` decision for the exact artifact hashes;
- validate the processor output schema and expected animal/target identity;
- construct and display a deterministic incorporation preview;
- require a second explicit confirmation separate from QC approval;
- lock and update the authoritative dataset only on Firebird;
- write an immutable receipt containing input, prior-dataset, and
  resulting-dataset hashes;
- make identical reapplication idempotent;
- refuse conflicting target versions rather than overwrite them;
- support a new approval cycle after corrected TOMLs or reruns;
- leave rejected, failed, and superseded attempts in history.

R3 success requires a copied-data test first. No production dataset may be
changed until that test and its reconciliation report are reviewed.

### R3 Implementation Boundary

R3 is implemented only for an isolated copied CSV dataset. It adds
`tracking_target_id` explicitly from the approved ledger rather than inferring
scientific identity from filenames. Preview and confirmation are separate
commands; confirmation requires the preview-file hash as a token. The copied
dataset is hash-checked, exclusively locked, and atomically replaced, and the
receipt records the prior and resulting dataset hashes. Production paths and
production-data claims are refused.

### R3 Result

Status: successful isolated copied-data run on 2026-07-29.

- The approved R1 result and review hashes matched QC approval event 2.
- Preview proposed adding two animal rows to an empty schema-matched copy.
- The copied dataset remained unchanged until the separate confirmation.
- Confirmation recorded authenticated SSH user `vformic1-swat`, the approval
  event, confirmation token, and before/after dataset hashes.
- A second identical confirmation returned the original receipt and added no
  rows.
- The resulting copied dataset hash exactly matched the preview hash.
- The receipt explicitly records `production_data=false`.

Conclusion: R3 demonstrated the approval-to-incorporation boundary on copied
data. Connecting it to an authoritative scientific dataset remains a separate
future production-adoption decision.

## Reset Stage R4: Production-Readiness Trial

Goal: stabilize the vertical slice before presenting it through a GUI.

Deliverables:

- close every context-managed registry connection under Python 3.13;
- provide one operator CLI for status, QC decisions, incorporation preview,
  and incorporation confirmation;
- report one current state and next action per target;
- revalidate artifact hashes whenever status is read;
- test multiple targets representing approval, rejection, and failure;
- retain the SSH-only and copied-data boundaries.

### R4 Result

Status: successful production-readiness trial on 2026-07-29.

- Context-managed registry connections now close after commit or rollback;
  registry and remote-backend tests emit no Python 3.13 `ResourceWarning`.
- The consolidated CLI reports one state, integrity result, next action, and
  latest event per target.
- Three-target tests cover approved, rejected, and failed paths.
- A changed artifact overrides workflow state with
  `ARTIFACT_HASH_MISMATCH` and `STOP_AND_INVESTIGATE`.
- The deployed Firebird command reported the real isolated target as
  `INCORPORATED_IN_TEST_COPY`, with valid artifacts and next action `COMPLETE`.
- No production path or authoritative dataset was added to the R4 config.

## Reset Stage R5: Thin GUI Prototype

R5 is the next stage. It will be a small Mac interface over the R4 JSON command,
not a new workflow engine. The first screen should show a queue with:

- target/video name;
- current stage;
- next required action;
- artifact-integrity warning;
- buttons only for actions valid in the selected state.

The initial prototype should support review, approve/reject with a reason,
retry request, incorporation preview, and copied-data confirmation. It should
be tested with the same isolated Firebird targets before any production
adoption decision.

### R5 Requirements

- one queue rather than multiple workflow tabs;
- non-blocking SSH calls so selecting or refreshing does not beachball;
- large, always-visible horizontal and vertical scrollbars on the queue and
  diagnostic log;
- a resizable layout that remains usable on a laptop screen;
- a full diagnostic panel containing timestamps, commands, stdout, stderr, and
  errors;
- one-click copying and saving of diagnostic logs;
- review PDFs downloaded as disposable Mac copies and opened in the normal
  full-size PDF viewer;
- destructive or scientific decisions require explicit confirmation;
- artifact-integrity failure disables every workflow mutation.

### R5 Result

Status: implemented as an isolated Mac GUI prototype on 2026-07-29.

- The GUI presents one resizable queue with current stage, next action,
  integrity status, and event number.
- Queue and diagnostic tables have large, permanently visible horizontal and
  vertical scrollbars.
- SSH work runs outside the Tk event loop to avoid interface beachballs.
- The diagnostic panel records timestamps, commands, stdout, stderr, and
  errors, with Copy, Save, and Clear controls.
- State-specific buttons support PDF review, approval, rejection with reason,
  retry requests, and copied-data incorporation preview/confirmation.
- Artifact hash mismatch enables no mutating action.
- The review PDF is downloaded as a disposable Mac copy and opened with the
  normal macOS PDF application.
- The deployed R4 response includes the verified remote review path required
  by R5.

## Reset Stage R6: Rapid Review

Goal: make consecutive human approvals fast without weakening artifact
verification.

Requirements:

- cache review PDFs under the Mac user cache directory by SHA-256;
- verify every downloaded PDF against the Firebird-authoritative hash before
  making it available;
- prefetch the next five reviewable PDFs in the background;
- open an already verified cached PDF without another SSH transfer;
- display cache status directly in the queue;
- after approval or rejection, select and open the next verified
  `READY_FOR_QC` target automatically;
- never advance into a target with an artifact-integrity failure;
- keep cache files disposable and scientifically non-authoritative.

### R6 Result

Status: successful rapid-review implementation on 2026-07-29.

- R4 now returns the authoritative review-PDF SHA-256 with each status row.
- R5 caches PDFs by hash and verifies partial downloads before atomic cache
  promotion.
- The GUI prefetches up to five upcoming review PDFs without blocking Tk.
- Approval and rejection refresh the queue, select the next verified
  `READY_FOR_QC` target, and open its cached PDF.
- The queue reports `Cached`, `Not cached`, or `Unavailable`.
- The real 668,140-byte R1 review PDF was prefetched and its local cache hash
  matched Firebird:
  `ccd07f4f67f96e401bdb9c9fec319ea1c6c114841a8e2f708ff4abce82e34a16`.
- Cached files remain disposable display copies and are never used as
  scientific authority.

## Reset Stage R7: IDtracker Submission and Monitoring

R7 is the next planned stage. The current GUI begins at completed
post-processing review; it does not yet submit a new target to IDtracker.

R7 should extend the same single queue with:

- `READY_FOR_IDTRACKER`, `QUEUED`, `RUNNING`, `FAILED`, and
  `READY_FOR_POSTPROCESSING` states;
- explicit submission of approved video/TOML targets through the tested
  Snakemake SLURM executor;
- SLURM job ID, submission time, elapsed state, and failure diagnostics;
- safe retry as a new attempt without erasing the failed attempt;
- automatic transition into post-processing after validated IDtracker output;
- no client-supplied shell command and no direct Mac access to Firebird files.

### R7 Result

Status: successful isolated submission and monitoring trial on 2026-07-29.

- The Mac may select only a server-configured target ID; commands, Snakefiles,
  and paths remain server-owned.
- Submission creates a durable attempt and immediately returns while a detached
  Firebird coordinator runs Snakemake with the SLURM executor.
- Active targets cannot be double-submitted; retries create a new attempt and
  retain failed attempts and logs.
- The GUI automatically refreshes queued/running work every ten seconds.
- IDtracker and post-processing phases use plain-language numbered labels.
- The main table is sparse; **Details…** exposes technical status and can load
  the last 200 run-log lines into the copyable diagnostic panel.
- A real isolated submission created attempt
  `attempt_4c76ec33fc56411e962a42023a627685`, returned immediately as queued,
  ran Snakemake, correctly found the existing outputs current, imported the QC
  receipt idempotently, and finished `READY_FOR_QC`.
- The established approval and incorporation history remained authoritative,
  so the visible target correctly stayed
  `8 of 8 — Complete in the test copy`.

### R7 Operator Display

The main GUI table remains intentionally sparse:

- file or target;
- plain-language numbered pipeline position;
- next human action;
- prominent warning only when intervention is required.

The **Details…** window contains internal state, attempt number, coordinator
PID, timestamps, paths, hashes, and failure information. It can load the last
200 lines of the Firebird run log into the copyable diagnostic panel.

## Revised Implementation Priority After R7

The isolated backend actions exist, but the GUI currently exposes only one
already-complete target. Disabled state-specific buttons are therefore
technically correct but impossible for an operator to evaluate. Before adding
more production scope, every important button must be exercised through the
GUI against copied Firebird targets.

### Reset Stage R8: Actionable Test Queue

Goal: make the GUI testable as a workflow rather than as a completed-status
viewer.

Create isolated copied-data targets representing:

- ready to submit to IDtracker;
- queued/running;
- IDtracker or post-processing failure;
- ready to run the Python post-processing script;
- ready for PDF review;
- rejected and eligible for correction/rerun;
- approved and ready for copied-data incorporation;
- complete.

Requirements:

- every enabled GUI button must invoke a real isolated backend action;
- disabled buttons must show a short explanation of why they are unavailable;
- show visible progress or completion feedback after every click;
- test **Submit to IDtracker**, **Run Python analysis**, **Approve**,
  **Reject**, **Request rerun**, **Preview incorporation**, and **Confirm**;
- preserve attempt, rejection, correction, and rerun history;
- advance to the next reviewable target after approval or rejection;
- include a one-command reset that recreates the copied test queue;
- make no production writes.

R8 is the immediate next priority. It will reveal interface problems before
discovery adds many files.

#### R8 Result

Status: successful actionable copied-data queue on 2026-07-30.

- One reset command creates seven isolated targets covering ready for
  IDtracker, ready for Python analysis, ready for review, rejected, failed,
  approved, and complete.
- The reset refuses to run while attempts are queued/running and can delete
  only the exact `snakemake_r8/work` directory.
- The Mac GUI now points to the R8 test configuration and explains why buttons
  are enabled or disabled for the selected pipeline position.
- **Approve**, **Request rerun**, failure-log loading, incorporation preview,
  and confirmation were exercised against the Firebird test queue.
- Confirmed copied-data incorporation advanced immediately to
  `8 of 8 — Complete in the test copy`.
- **Run Python analysis** submitted real SLURM job `858264`, ran the
  authoritative post-processing rule using a copied completed IDtracker
  session, generated new review artifacts, and reached `READY_FOR_QC`.
- The R8 queue was reset after verification so the operator can test all seven
  starting states.
- No production path, raw source, or authoritative dataset was modified.

### Reset Stage R9: Discovery, Stills, Cells, and TOML Setup

Goal: add the beginning of the real daily workflow.

Requirements:

- keep the queue searchable and sortable by filename, cell, pipeline stage,
  and attention/review status, with a one-click ready-for-review filter;
- recursively inventory configured central Firebird folders for MP4 and AVI;
- compare canonical path, filename evidence, content hash, and registry
  provenance rather than file creation/modification dates;
- report new, known, changed, missing, partial, and too-new files;
- find TOMLs whose content references each video;
- show confirmed TOMLs, suggested matches, and cells lacking TOMLs;
- generate one Firebird-side still only when missing, hash it, and cache the
  disposable PNG on the Mac;
- open the still at full size and provide BA A1-D5 and fight A1-C4 cell grids
  with Check all and Uncheck all;
- create only missing TOMLs and never duplicate an existing cell target;
- require explicit approval of suggested matches and occupied cells;
- present ordinary file, cell, TOML, and next-action information in natural
  language; keep paths, hashes, raw JSON, and logs in a secondary technical
  view;
- never auto-register, auto-attach, overwrite, or silently infer identity.

Successful setup moves a target to the human-readable state:
`2 of 8 — Ready to run IDtracker`.

#### R9 Result

Status: focused discovery and setup-review interface implemented on 2026-08-03.

- The dedicated Mac screen uses SSH only and is fixed to the isolated Firebird
  test backend for operator testing.
- The central copied-video queue is searchable, filterable, sortable, and
  reports video type, setup position, selected cells, and cells missing TOMLs.
- **Scan central folders** calls the existing conservative recursive inventory,
  reports new/changed/too-new/partial/issue counts, and explicitly states that
  nothing was approved automatically.
- Selecting a video loads its filename-based and TOML-content evidence without
  blocking Tk, downloads one hash-verified Firebird-generated still, and opens
  the original still in a real full-screen window.
- BA A1-D5 and fight A1-C4 grids include **Check all** and **Uncheck all**.
- TOMLs appear beside their suggested cells with plain-language evidence;
  approval requires an explicit TOML selection and refuses two selected TOMLs
  for one cell.
- **Approve this video setup** shows a final natural-language summary and uses
  the existing immutable, duplicate-safe Firebird registration and TOML import
  boundary. Raw videos and source TOMLs remain unchanged.
- A copyable diagnostic window is available from the main screen.
- Real read-only Firebird verification found six copied videos, 20 matches for
  the selected BA video, and a hash-verified frame-2000 still. No setup was
  approved during developer verification.
- Operator feedback moved TOML review into its own tab, made every R9 table
  sortable by its column headers, and replaced the static full-screen still
  with an in-app viewer supporting fit, 100%, zoom in/out, mouse-wheel zoom,
  click-drag panning, and visible scrollbars.

### Reset Stage R10: Multi-Target IDtracker Execution

Goal: harden the R7 submission proof for daily multi-user operation.

Requirements:

- submit approved targets through the server-owned Snakemake SLURM executor;
- show queued/running progress without blocking the Mac GUI;
- record SLURM job ID, attempt number, authenticated submitter, and timestamps;
- prevent double submission;
- detect validated IDtracker completion rather than relying only on exit code;
- expose failed-job logs in **Details…** and the copyable diagnostic panel;
- retry as a new attempt while preserving the failed attempt;
- test simultaneous copied targets submitted by different authenticated users.

### Reset Stage R11: Python Post-Processing

Goal: connect validated IDtracker output to the authoritative Python
post-processing implementation.

Requirements:

- use the current `IDtracker_postprocessing_prototype` code on Firebird;
- require an explicit positive analysis start frame and preserve its source;
- expose the prototype's supported scientific parameters as validated,
  documented controls; store the complete immutable settings and settings
  hash for every attempt rather than editing an earlier attempt;
- offer **Run Python analysis** when automatic handoff has not occurred;
- run through SLURM with visible queued/running/failure states;
- produce and hash exactly one review CSV and PDF per attempt;
- preserve failed and superseded attempts;
- prefetch the finished PDF into the verified rapid-review cache;
- move successful targets to `6 of 8 — Ready for your review`.

### Reset Stage R12: Approval, Rejection, and Scientific Reruns

Goal: complete the human correction loop.

Requirements:

- make Approve and Reject operate on the exact displayed PDF/CSV hashes;
- require a reason for rejection;
- provide pre-populated rejection categories plus a required operator note;
- after rejection, show whether the correction requires a new TOML,
  IDtracker rerun, post-processing rerun, or review-only correction;
- version corrected TOMLs without altering raw sources;
- provide validated TOML parameter controls for explicitly supported settings,
  including detection threshold and blob-size limits, and show old versus new
  values before creating the new version;
- use dropdown choices for the rerun stage and preserve the selected category,
  free-text reason, changed parameters, and authenticated operator;
- create new IDtracker and post-processing attempts as needed;
- preserve every prior attempt and decision;
- begin a new approval cycle for new artifact hashes;
- automatically open the next cached review PDF.

### Reset Stage R13: Controlled Data Incorporation

Goal: promote approved results only after the complete operational loop is
trusted.

Requirements:

- preview exact additions and conflicts;
- show target, video, cell, animal-row examples, destination, and plain-language
  duplicate classification before confirmation;
- refuse exact duplicates and prior incorporations; show existing and proposed
  records side by side for possible or conflicting video/cell duplicates and
  never silently overwrite them;
- require confirmation separate from scientific approval;
- test repeatedly against copied authoritative data;
- retain input, before, proposed, and resulting hashes;
- keep identical reapplication idempotent;
- refuse conflicting target versions;
- require a separate explicit production-adoption decision before configuring
  the authoritative dataset path.

### Reset Stage R14: Multi-User Acceptance and Mac Packaging

Goal: validate the whole workflow with lab users before release.

Requirements:

- test concurrent SSH users and serialized Firebird mutations;
- provide a signed or clearly documented Mac application build;
- remember only non-sensitive connection settings;
- include connection diagnostics and exportable logs;
- write a short visual testing guide;
- run an acceptance trial on several copied daily sessions;
- document backup, recovery, upgrade, and support procedures.
