#!/usr/bin/env bash
# Open the local development GUI with the isolated Firebird test profile.
set -euo pipefail

script_directory="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repository_root="$(cd "$script_directory/../.." && pwd)"
test_root="/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing"
profile_path="${TMPDIR:-/tmp}/idtracker-workflow-firebird-test-profile.json"

if [[ ! -f "$repository_root/pyproject.toml" ]]; then
  echo "Repository root is invalid: $repository_root" >&2
  exit 1
fi

umask 077
cat > "$profile_path" <<EOF
{
  "host": "firebird",
  "user": "vformic1-swat",
  "remote_command": "$test_root/backend/venv/bin/idtracker-firebird-backend",
  "remote_config_path": "$test_root/backend/config/backend.json"
}
EOF

echo "Opening the GUI with the Firebird test profile: $profile_path"
PYTHONPATH="$repository_root/src" python3 -m idtracker_workflow_manager.mac_app \
  --profile "$profile_path"
