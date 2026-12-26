#!/usr/bin/env bash
# One-click macOS / Linux launcher for the SimpleAutoResearch Desktop Workbench.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PROJECT_ROOT="${SIMPLE_AR_PROJECT_ROOT:-$REPO_ROOT}"

EXTRA_ARGS=()
HAS_PROJECT=0
for arg in "$@"; do
  if [[ "$arg" == "--project-root" || "$arg" == --project-root=* ]]; then
    HAS_PROJECT=1
  fi
  EXTRA_ARGS+=("$arg")
done

BASE_ARGS=()
if [[ "$HAS_PROJECT" -eq 0 ]]; then
  BASE_ARGS+=(--project-root "$PROJECT_ROOT")
fi

if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  export PYTHONPATH="$REPO_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
  exec "$REPO_ROOT/.venv/bin/python" -m simple_ar.desktop "${BASE_ARGS[@]}" "${EXTRA_ARGS[@]}"
elif command -v simple-ar-desktop >/dev/null 2>&1; then
  exec simple-ar-desktop "${BASE_ARGS[@]}" "${EXTRA_ARGS[@]}"
elif command -v uv >/dev/null 2>&1; then
  cd "$REPO_ROOT"
  exec uv run simple-ar-desktop "${BASE_ARGS[@]}" "${EXTRA_ARGS[@]}"
else
  echo "Error: neither $REPO_ROOT/.venv/bin/python, simple-ar-desktop, nor uv was found." >&2
  echo "Run: uv sync --locked --extra desktop" >&2
  exit 1
fi
