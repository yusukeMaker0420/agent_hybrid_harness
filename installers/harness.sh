#!/usr/bin/env sh
# guarded-ai-dev-harness POSIX shell wrapper (macOS / Linux / WSL)
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
if [ -x "$SCRIPT_DIR/.venv/bin/guarded-harness" ]; then
  exec "$SCRIPT_DIR/.venv/bin/guarded-harness" "$@"
elif command -v guarded-harness >/dev/null 2>&1; then
  exec guarded-harness "$@"
else
  echo "guarded-harness not found. Install with: pip install guarded-ai-dev-harness" >&2
  exit 2
fi
