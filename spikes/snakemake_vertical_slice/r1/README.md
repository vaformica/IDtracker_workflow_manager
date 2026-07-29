# R1: One Copied Real Firebird Target

This stage runs only inside:

```text
/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing/snakemake_r1
```

It uses a copied fight video and copied A1 TOML. The IDtracker command
explicitly overrides the TOML's original `video_paths` and supplies an
isolated `output_dir`; this prevents output beside the production video.

R1 stops after producing a review CSV and PDF. It does not make a QC approval,
change the production registry, or incorporate statistical data.

The intended Firebird command is:

```bash
/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing/snakemake_venv/bin/snakemake \
  --snakefile Snakefile \
  --configfile firebird_config.json \
  --executor slurm \
  --jobs 2 \
  --printshellcmds \
  --rerun-incomplete
```
