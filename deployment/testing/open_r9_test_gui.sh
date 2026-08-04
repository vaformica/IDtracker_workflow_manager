#!/usr/bin/env bash
# Open the focused R9 GUI against the isolated Firebird test backend.
set -euo pipefail

script_directory="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repository_root="$(cd "$script_directory/../.." && pwd)"

PYTHONPATH="$repository_root/src" python3 \
  "$repository_root/spikes/snakemake_vertical_slice/r9/gui.py"
