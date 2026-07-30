#!/bin/sh
set -eu

ssh firebird '
  cd /data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing/snakemake_r8/source &&
  python3 reset_test_queue.py --config reset_config.json
'
