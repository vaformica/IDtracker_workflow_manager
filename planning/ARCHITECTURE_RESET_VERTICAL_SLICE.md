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

Do not implement without a separate user request.

Use one copied test video, one copied real TOML, and the isolated Firebird test
area to replace the simulated IDtracker and post-processing rules with narrow
adapters. Preserve the existing SQLite IDs and human approval records, but do
not use the current Prefect run manager. Success requires one real test target
to reach a reviewable post-processing artifact with no production writes.
