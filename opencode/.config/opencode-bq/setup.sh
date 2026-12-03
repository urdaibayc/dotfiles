#!/usr/bin/env bash
# One-time bootstrap: service account, dataset, IAM, key, first export.
# Prerequisite:  gcloud auth login
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="${PROJECT:-urdaibayc-437101}"
DATASET="${DATASET:-opencode}"
LOCATION="${LOCATION:-US}"
SA_NAME="${SA_NAME:-opencode-bq-export}"
SA_EMAIL="$SA_NAME@$PROJECT.iam.gserviceaccount.com"
KEY="$HERE/sa.json"
ISO_CONFIG="$HERE/gcloud"

if ! command -v gcloud >/dev/null 2>&1; then
  echo "gcloud is required but was not found on PATH." >&2
  exit 1
fi

if ! gcloud auth list --filter=status:ACTIVE --format="value(account)" | grep -q .; then
  cat >&2 <<'EOF'
No active gcloud account.

Run:
  gcloud auth login
then re-run this script.
EOF
  exit 1
fi

echo "==> project: $PROJECT"
gcloud config set project "$PROJECT" >/dev/null
gcloud services enable bigquery.googleapis.com --project "$PROJECT" >/dev/null

echo "==> service account: $SA_EMAIL"
if ! gcloud iam service-accounts describe "$SA_EMAIL" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud iam service-accounts create "$SA_NAME" --project "$PROJECT" \
    --display-name="OpenCode DB -> BigQuery export"
fi

# Required to run load jobs; does not grant access to any data.
gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:$SA_EMAIL" \
  --role=roles/bigquery.jobUser --quiet >/dev/null

echo "==> dataset: $PROJECT:$DATASET ($LOCATION)"
if ! bq --project_id="$PROJECT" show --dataset "$PROJECT:$DATASET" >/dev/null 2>&1; then
  bq --project_id="$PROJECT" --location="$LOCATION" mk --dataset \
    --description="Mirror of the local OpenCode SQLite database" "$PROJECT:$DATASET"
fi

echo "==> dataset-scoped WRITER for $SA_EMAIL"
if ! python3 - "$PROJECT" "$DATASET" "$SA_EMAIL" <<'PY'
import json
import os
import subprocess
import sys
import tempfile

project, dataset, email = sys.argv[1:4]
ref = f"{project}:{dataset}"
shown = subprocess.run(
    ["bq", "--project_id", project, "show", "--format=prettyjson", "--dataset", ref],
    capture_output=True, text=True, check=True,
)
meta = json.loads(shown.stdout)
access = meta.setdefault("access", [])
if not any(entry.get("userByEmail") == email for entry in access):
    access.append({"role": "WRITER", "userByEmail": email})
with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
    json.dump(meta, handle)
    path = handle.name
try:
    subprocess.run(["bq", "--project_id", project, "update", "--source", path, ref], check=True)
finally:
    os.unlink(path)
print(f"granted WRITER on {ref} to {email}")
PY
then
  echo "WARNING: dataset IAM update failed; falling back to project-level dataEditor." >&2
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:$SA_EMAIL" \
    --role=roles/bigquery.dataEditor --quiet >/dev/null
fi

echo "==> service account key"
if [ ! -f "$KEY" ]; then
  if gcloud iam service-accounts keys create "$KEY" \
      --iam-account="$SA_EMAIL" --project "$PROJECT" --quiet; then
    chmod 600 "$KEY"
  else
    echo "WARNING: could not create a service account key (org policy?)." >&2
    echo "The automation will not authenticate until a key exists at $KEY." >&2
    exit 1
  fi
fi
chmod 600 "$KEY"

echo "==> isolated gcloud config at $ISO_CONFIG"
mkdir -p "$ISO_CONFIG"
CLOUDSDK_CONFIG="$ISO_CONFIG" gcloud auth activate-service-account --key-file="$KEY" --quiet
CLOUDSDK_CONFIG="$ISO_CONFIG" gcloud config set project "$PROJECT" >/dev/null

if ! CLOUDSDK_CONFIG="$ISO_CONFIG" bq --project_id="$PROJECT" show --dataset "$PROJECT:$DATASET" >/dev/null 2>&1; then
  echo "BigQuery auth check FAILED for the service account." >&2
  exit 1
fi
echo "BigQuery auth OK"

echo "==> first export"
"$HERE/run.sh" --verbose

if [ -f "$HERE/automation.id" ] && command -v opencode >/dev/null 2>&1; then
  AUTOMATION_ID="$(cat "$HERE/automation.id")"
  if opencode api post "/api/experimental/automation/$AUTOMATION_ID/resume" >/dev/null 2>&1; then
    echo "resumed automation $AUTOMATION_ID"
  else
    echo "could not resume automation $AUTOMATION_ID; resume it from the agent."
  fi
fi

echo "Done."
