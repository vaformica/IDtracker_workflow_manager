# R7: IDtracker Submission and Monitoring

R7 launches only server-configured Snakemake targets. The Mac supplies a target
ID, never a command or arbitrary file path. A detached Firebird coordinator
runs Snakemake with the SLURM executor, records a durable attempt, and imports
the completed post-processing receipt into the QC queue.

Retries create a new attempt and retain the failed attempt. The operator-facing
GUI uses plain-language numbered pipeline stages; internal state codes remain
available in the diagnostic log.
