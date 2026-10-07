#!/usr/bin/env bash
# Run a hook script with the project's Python: .venv first (so Django is
# importable), then python3 / python on PATH. Works on Linux, macOS and
# Windows (Git Bash).
root="${CLAUDE_PROJECT_DIR:-$(pwd)}"
for candidate in "$root/.venv/bin/python" "$root/.venv/Scripts/python.exe"; do
  if [ -x "$candidate" ]; then exec "$candidate" "$@"; fi
done
if command -v python3 >/dev/null 2>&1; then exec python3 "$@"; fi
exec python "$@"
