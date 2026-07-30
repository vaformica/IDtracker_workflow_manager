# R8: Actionable Test Queue

R8 creates seven isolated targets so every major state-specific GUI action can
be evaluated. Resetting deletes only the explicitly named `snakemake_r8/work`
directory beneath the Firebird testing root.

The queue includes targets ready for IDtracker, Python analysis, PDF review,
rerun, copied-data incorporation, and a deliberate failure plus a completed
target. All review artifacts are copied test references; production data is
never configured.

Reset from the Mac repository:

```bash
deployment/testing/reset_r8_test_queue.sh
```

Then launch the normal test GUI. During R8 it points at
`r8/source/r4_test_config.json`.
