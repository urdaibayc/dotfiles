#!/usr/bin/env bash
# Wrapper used by the OpenCode automation.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export CLOUDSDK_CONFIG="${CLOUDSDK_CONFIG:-$HERE/gcloud}"
export GOOGLE_APPLICATION_CREDENTIALS="${GOOGLE_APPLICATION_CREDENTIALS:-$HERE/sa.json}"
export PYTHONWARNINGS="ignore"

STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/opencode-bq"
mkdir -p "$STATE_DIR"

/usr/bin/python3 "$HERE/export.py" --config "$HERE/config.json" "$@" 2>&1 | tee -a "$STATE_DIR/export.log"
