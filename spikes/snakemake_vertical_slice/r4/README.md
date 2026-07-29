# R4: Production-Readiness Trial

R4 provides one small JSON CLI over the isolated R2 QC and R3 incorporation
commands. Its `status` view reports one state and next action per target while
rechecking the current CSV and PDF hashes.

This remains a test-only interface. It is the stable seam for the R5 GUI:
the GUI should display these states and invoke these explicit actions over SSH,
without opening SQLite on the Mac.

Firebird status command:

```bash
python3 workflow.py --config firebird_config.json status
```
