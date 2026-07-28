#!/usr/bin/env bash
# Set up the isolated Firebird test backend and its fixed example fixture.
# Run from any directory on this Mac: deployment/testing/setup_firebird_test.sh
set -euo pipefail

script_directory="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repository_root="$(cd "$script_directory/../.." && pwd)"
firebird_alias="firebird"
test_root="/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing"
remote_source="$test_root/backend_source/IDtracker_workflow_manager"
install_prefix="$test_root/backend"
config_source="$test_root/config/backend-test.json"
registry_root="$test_root/registry"
video_root="$test_root/2026_Videos_sample"
legacy_root="$test_root/legacy_examples"
toml_root="$legacy_root/tomls"
ffmpeg_path="/home/vformic1-swat/miniconda3/envs/ffmpeg_env/bin/ffmpeg"
ba_video_source="/data/labs/vformic1-swat-lab/2026_Videos/2026_BA/2026_BA_Recorded/Camera_1_40169154_20260629_1319_ACT1.mp4"
fight_video_source="/data/labs/vformic1-swat-lab/2026_Videos/2026_Fights/2026_Fights_Recorded/Camera_1_40169154_20260630_1342_FIGHT_ACT1.mp4"
ba_video_source_2="/data/labs/vformic1-swat-lab/2026_Videos/2026_BA/2026_BA_Recorded/Camera_1_40169154_20260627_1316_ACT1.mp4"
ba_video_source_3="/data/labs/vformic1-swat-lab/2026_Videos/2026_BA/2026_BA_Recorded/Camera_1_40169154_20260627_1614_ACT2.mp4"
fight_video_source_2="/data/labs/vformic1-swat-lab/2026_Videos/2026_Fights/2026_Fights_Recorded/Camera_1_40169154_20260701_1332_FIGHT_ACT1.mp4"
fight_video_source_3="/data/labs/vformic1-swat-lab/2026_Videos/2026_Fights/2026_Fights_Recorded/Camera_1_40169154_20260701_1621_FIGHT_ACT2.mp4"
ba_toml_source="/data/labs/vformic1-swat-lab/2026_Videos/2026_BA/2026_BA_IDTrackerai_files/Camera_1_40169154_20260629_1319_ACT1"
fight_toml_source="/data/labs/vformic1-swat-lab/2026_Videos/2026_Fights/2026_Fight_IDTracker_Files/Camera_1_40169154_20260630_1342_FIGHT_ACT1"
ba_toml_source_2="/data/labs/vformic1-swat-lab/2026_Videos/2026_BA/2026_BA_IDTrackerai_files/Camera_1_40169154_20260627_1316_ACT1"
ba_toml_source_3="/data/labs/vformic1-swat-lab/2026_Videos/2026_BA/2026_BA_IDTrackerai_files/Camera_1_40169154_20260627_1614_ACT2"
fight_toml_source_2="/data/labs/vformic1-swat-lab/2026_Videos/2026_Fights/2026_Fight_IDTracker_Files/Camera_1_40169154_20260701_1332_FIGHT_ACT1"
fight_toml_source_3="/data/labs/vformic1-swat-lab/2026_Videos/2026_Fights/2026_Fight_IDTracker_Files/Camera_1_40169154_20260701_1621_FIGHT_ACT2"
fight_session_source="$fight_toml_source/idtracker_sessions/Camera_1_40169154_20260630_1342_FIGHT_ACT1/Camera_1_40169154_20260630_1342_FIGHT_ACT1__A1"
dry_run="false"

usage() {
  echo "Usage: $0 [--dry-run]"
}

if [[ "${1:-}" == "--dry-run" ]]; then
  dry_run="true"
  shift
elif [[ $# -gt 0 ]]; then
  usage >&2
  exit 2
fi

if [[ ! -f "$repository_root/pyproject.toml" ]]; then
  echo "Repository root is invalid: $repository_root" >&2
  exit 1
fi

if [[ "$test_root" != "/data/labs/vformic1-swat-lab/IDtracker_workflow_manager_testing" ]]; then
  echo "Refusing an unexpected test root: $test_root" >&2
  exit 1
fi

ssh "$firebird_alias" 'hostname; whoami; python3 --version'

if [[ "$dry_run" == "true" ]]; then
  rsync -an --exclude '.git/' --exclude 'dist/' --exclude '__pycache__/' \
    --exclude '*.pyc' --exclude '.venv/' --exclude 'venv/' --exclude 'venv-mac/' \
    "$repository_root/" "$firebird_alias:$remote_source/"
  ssh "$firebird_alias" "test -f '$ba_video_source' && test -f '$fight_video_source' && test -f '$ba_video_source_2' && test -f '$ba_video_source_3' && test -f '$fight_video_source_2' && test -f '$fight_video_source_3' && test -d '$ba_toml_source' && test -d '$fight_toml_source' && test -d '$ba_toml_source_2' && test -d '$ba_toml_source_3' && test -d '$fight_toml_source_2' && test -d '$fight_toml_source_3' && test -f '$fight_session_source/session.json' && test -f '$fight_session_source/trajectories/trajectories.npy' && test -x '$ffmpeg_path'"
  echo "Dry run passed. No Firebird files were created or changed."
  exit 0
fi

ssh "$firebird_alias" "mkdir -p '$remote_source' '$test_root/config' '$registry_root'"
rsync -a --exclude '.git/' --exclude 'dist/' --exclude '__pycache__/' \
  --exclude '*.pyc' --exclude '.venv/' --exclude 'venv/' --exclude 'venv-mac/' \
  "$repository_root/" "$firebird_alias:$remote_source/"

ssh "$firebird_alias" "
  set -e
  mkdir -p '$video_root' '$toml_root/BA' '$toml_root/FIGHT' \\
    '$legacy_root/sessions/FIGHT_A1/trajectories/trajectories_csv'
  cp -n --preserve=timestamps '$ba_video_source' '$fight_video_source' \\
    '$ba_video_source_2' '$ba_video_source_3' '$fight_video_source_2' '$fight_video_source_3' \\
    '$video_root/'
  cp -n --preserve=timestamps '$ba_toml_source/'*.toml '$toml_root/BA/'
  cp -n --preserve=timestamps '$fight_toml_source/'*.toml '$toml_root/FIGHT/'
  cp -n --preserve=timestamps '$ba_toml_source_2/'*.toml '$ba_toml_source_3/'*.toml '$toml_root/BA/'
  cp -n --preserve=timestamps '$fight_toml_source_2/'*.toml '$fight_toml_source_3/'*.toml '$toml_root/FIGHT/'
  cp -n --preserve=timestamps '$fight_session_source/session.json' \\
    '$legacy_root/sessions/FIGHT_A1/'
  cp -n --preserve=timestamps '$fight_session_source/trajectories/trajectories.npy' \\
    '$legacy_root/sessions/FIGHT_A1/trajectories/'
  cp -n --preserve=timestamps \\
    '$fight_session_source/trajectories/trajectories_csv/trajectories.csv' \\
    '$legacy_root/sessions/FIGHT_A1/trajectories/trajectories_csv/'
  test -f '$video_root/Camera_1_40169154_20260629_1319_ACT1.mp4'
  test -f '$video_root/Camera_1_40169154_20260630_1342_FIGHT_ACT1.mp4'
  test -f '$video_root/Camera_1_40169154_20260627_1316_ACT1.mp4'
  test -f '$video_root/Camera_1_40169154_20260627_1614_ACT2.mp4'
  test -f '$video_root/Camera_1_40169154_20260701_1332_FIGHT_ACT1.mp4'
  test -f '$video_root/Camera_1_40169154_20260701_1621_FIGHT_ACT2.mp4'
  test -f '$toml_root/BA/Camera_1_40169154_20260627_1316_ACT1_A1.toml'
  test -f '$toml_root/BA/Camera_1_40169154_20260627_1614_ACT2_A1.toml'
  test -f '$toml_root/FIGHT/Camera_1_40169154_20260701_1332_FIGHT_ACT1_A1.toml'
  test -f '$toml_root/FIGHT/Camera_1_40169154_20260701_1621_FIGHT_ACT2_A1.toml'
  test -d '$toml_root'
  test -f '$legacy_root/sessions/FIGHT_A1/session.json'
  test -f '$legacy_root/sessions/FIGHT_A1/trajectories/trajectories.npy'
  test -x '$ffmpeg_path'
"

local_config="$(mktemp "${TMPDIR:-/tmp}/idtracker-firebird-test-config.XXXXXX")"
trap 'rm -f "$local_config"' EXIT
cat > "$local_config" <<EOF
{
  "registry_root": "$registry_root",
  "video_roots": ["$video_root"],
  "toml_roots": ["$toml_root"],
  "search_roots": ["$test_root"],
  "legacy_roots": ["$video_root", "$legacy_root"],
  "ffmpeg_executable": "$ffmpeg_path",
  "minimum_file_age_seconds": 300,
  "required_stable_scans": 2,
  "video_extensions": [".avi", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg"]
}
EOF
scp "$local_config" "$firebird_alias:$config_source"

ssh "$firebird_alias" "bash '$remote_source/deployment/firebird/install_backend.sh' --prefix '$install_prefix' --source '$remote_source' --config '$config_source' --replace-config"

health_request='{"protocol_version":1,"request_id":"firebird-test-health","action":"health","parameters":{}}'
printf '%s\n' "$health_request" | ssh "$firebird_alias" "$install_prefix/venv/bin/idtracker-firebird-backend --config $install_prefix/config/backend.json --request"

echo "Firebird test backend is ready."
echo "Backend command: $install_prefix/venv/bin/idtracker-firebird-backend"
echo "Backend config:  $install_prefix/config/backend.json"
echo "Video root:      $video_root"
echo "Legacy root:     $legacy_root"
