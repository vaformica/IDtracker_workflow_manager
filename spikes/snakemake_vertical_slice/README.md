# Snakemake Vertical-Slice Spike

This isolated spike models one `video x cell` path. It uses fake inputs and
never contacts Firebird or changes the production registry.

With Snakemake installed:

```bash
cd spikes/snakemake_vertical_slice
snakemake --snakefile Snakefile \
  --configfile example_config.json \
  --cores 1 \
  --printshellcmds
```

The Mac's current Python 3.10 environment resolves Snakemake 7.32.4 rather
than the current 9.x line. The isolated validation also required
`PuLP==2.7.0` because Snakemake 7 is incompatible with PuLP 3's renamed solver
API. A production decision must test a current Snakemake release in a
Firebird-compatible environment instead of adopting these temporary pins.

The final artifact is:

```text
work/final/approved_record.json
```

Run the same command again to confirm that Snakemake reports that everything
is up to date. Delete only `work/postprocessing/complete.json` and the final
receipt, then rerun to observe downstream-only recovery.

All files under `work/` are disposable simulated artifacts.
