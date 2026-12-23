#!/usr/bin/env bash
set -euo pipefail

# Trigger (optional) and download Windows & macOS desktop build artifacts from GitHub Actions
# (`Build Desktop Installers (Windows & macOS)`) for pre-release local/UTM verification.
#
# Usage:
#   deployments/fetch_ci_desktop_artifacts.sh [--trigger] [--ref <branch>] [--skip-macos-arm64] [--run-id <id>] [--out-dir <dir>]

TRIGGER=0
REF=""
RUN_ID=""
SKIP_ARM64=0
OUT_DIR="/tmp/localcpa-ci-artifacts"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --trigger)          TRIGGER=1; shift ;;
    --ref)              REF="$2"; shift 2 ;;
    --skip-macos-arm64) SKIP_ARM64=1; shift ;;
    --run-id)           RUN_ID="$2"; shift 2 ;;
    --out-dir)          OUT_DIR="$2"; shift 2 ;;
    *)
      echo "Usage: $0 [--trigger] [--ref <branch>] [--skip-macos-arm64] [--run-id <id>] [--out-dir <dir>]" >&2
      exit 2
      ;;
  esac
done

WORKFLOW="release-desktop.yml"

if [[ "$TRIGGER" == "1" ]]; then
  REF="${REF:-$(git rev-parse --abbrev-ref HEAD)}"
  if [[ "$SKIP_ARM64" == "1" ]]; then
    echo "Triggering $WORKFLOW on ref '$REF' (skip_macos_arm64=true; arm64 verified locally)..."
    gh workflow run "$WORKFLOW" --ref "$REF" -f skip_macos_arm64=true
  else
    echo "Triggering $WORKFLOW on ref '$REF'..."
    gh workflow run "$WORKFLOW" --ref "$REF"
  fi
  sleep 4
  RUN_ID="$(gh run list --workflow "$WORKFLOW" --branch "$REF" --limit 1 --json databaseId --jq '.[0].databaseId')"
  for attempt in 1 2 3; do
    echo "Watching workflow run $RUN_ID (attempt $attempt/3)..."
    if gh run watch "$RUN_ID" --exit-status; then
      break
    fi
    UNACQUIRED="$(gh api "repos/{owner}/{repo}/actions/runs/$RUN_ID/jobs" --jq '[.jobs[] | select(.conclusion == "cancelled" and .runner_name == "")] | length' 2>/dev/null || echo 0)"
    if [[ "$UNACQUIRED" -gt 0 && "$attempt" -lt 3 ]]; then
      echo "Hosted runner pool dropped $UNACQUIRED job(s) unacquired; re-running failed jobs..."
      gh run rerun "$RUN_ID" --failed
      sleep 5
      continue
    fi
    exit 1
  done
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
