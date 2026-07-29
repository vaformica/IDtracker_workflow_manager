# R3: Controlled Scientific-Data Incorporation

R3 previews and confirms incorporation into an isolated copied CSV dataset. It
does not point at the production data file.

The preview command requires the latest QC event to be `APPROVED`, verifies the
approved results hash, validates animal identities and exact CSV schema, and
writes a deterministic proposed dataset plus preview manifest.

Confirmation is a separate command requiring the preview's SHA-256 token. It
rechecks every hash, takes an exclusive lock, atomically replaces the copied
dataset, and writes an immutable incorporation receipt. Repeating the same
confirmation is idempotent; conflicting target rows are refused.

`tracking_target_id` is added explicitly during incorporation. R3 does not
infer a cell label from a filename.
