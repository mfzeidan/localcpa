#!/usr/bin/env bash
set -euo pipefail

# Trigger (optional) and download Windows & macOS desktop build artifacts from GitHub Actions
# (`Build Desktop Installers (Windows & macOS)`) for pre-release local/UTM verification.
#
# Usage:
#   deployments/fetch_ci_desktop_artifacts.sh [--trigger] [--ref <branch>] [--run-id <id>] [--out-dir <dir>]

TRIGGER=0
REF=""
RUN_ID=""
OUT_DIR="/tmp/localcpa-ci-artifacts"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --trigger) TRIGGER=1; shift ;;
    --ref)     REF="$2"; shift 2 ;;
    --run-id)  RUN_ID="$2"; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    *)
      echo "Usage: $0 [--trigger] [--ref <branch>] [--run-id <id>] [--out-dir <dir>]" >&2
      exit 2
      ;;
  esac
done

WORKFLOW="release-desktop.yml"

if [[ "$TRIGGER" == "1" ]]; then
  REF="${REF:-$(git rev-parse --abbrev-ref HEAD)}"
  echo "Triggering $WORKFLOW on ref '$REF'..."
  gh workflow run "$WORKFLOW" --ref "$REF"
  sleep 4
  RUN_ID="$(gh run list --workflow "$WORKFLOW" --branch "$REF" --limit 1 --json databaseId --jq '.[0].databaseId')"
  echo "Watching workflow run $RUN_ID..."
  gh run watch "$RUN_ID" --exit-status
fi

if [[ -z "$RUN_ID" ]]; then
  RUN_ID="$(gh run list --workflow "$WORKFLOW" --status success --limit 1 --json databaseId --jq '.[0].databaseId')"
fi

if [[ -z "$RUN_ID" ]]; then
  echo "ERROR: No successful $WORKFLOW run found." >&2
  exit 1
fi

rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR"
echo "Downloading desktop artifacts from run $RUN_ID into $OUT_DIR..."
gh run download "$RUN_ID" --dir "$OUT_DIR"
find "$OUT_DIR" -maxdepth 3 -type f -exec ls -lh {} +
