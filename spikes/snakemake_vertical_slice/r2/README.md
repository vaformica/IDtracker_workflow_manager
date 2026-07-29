# R2: Human QC and Recovery

R2 adds a small Firebird-side SQLite ledger and JSON CLI around completed
Snakemake targets. It deliberately does not add another GUI or change the
production workflow registry.

The ledger:

- imports only hash-verified, `UNREVIEWED` post-processing receipts;
- shows one current status and next action per target;
- records the authenticated operator, timestamp, exact artifact hashes, and
  reason for every decision, failure, and retry request;
- requires a reason for rejection and retry;
- retains the complete append-only event history;
- stops approved targets at `AWAIT_R3_INCORPORATION`.

Example:

```bash
python3 qc_ledger.py --database work/qc.sqlite import \
  ../r1/work/postprocessing/complete.json
python3 qc_ledger.py --database work/qc.sqlite queue
python3 qc_ledger.py --database work/qc.sqlite decide \
  R1_Camera_1_40169154_20260701_1332_FIGHT_ACT1_A1 APPROVED
```

Approval here means the exact PDF and CSV were reviewed. It does not modify
the final scientific dataset; that boundary is reserved for R3.
