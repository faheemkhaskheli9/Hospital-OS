"""Stop hook: before Claude says it's done, verify uncommitted work.

Runs only when Python or template files changed. Checks:
  1. manage.py check
  2. no missing migrations
  3. the full test suite (~12 s)
On failure exits 2, so Claude keeps working on the problem. It only blocks once
per stop (stop_hook_active), so it can never loop forever.
"""

import json
import os
import subprocess
import sys

data = json.load(sys.stdin)
if data.get("stop_hook_active"):
    sys.exit(0)

root = os.environ.get("CLAUDE_PROJECT_DIR", os.getcwd())


def run(*cmd, timeout=240):
    return subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=timeout)


status = run("git", "status", "--porcelain", "--untracked-files=all").stdout.splitlines()
changed = [line[3:].split(" -> ")[-1] for line in status]
if not any(p.endswith((".py", ".html")) and not p.startswith(".claude/") for p in changed):
    sys.exit(0)

problems = []

result = run(sys.executable, "manage.py", "check")
if result.returncode:
    problems.append("manage.py check failed:\n" + (result.stderr or result.stdout)[-1500:])

result = run(sys.executable, "manage.py", "makemigrations", "--check", "--dry-run")
if result.returncode:
    problems.append(
        "Missing migration (run makemigrations; add an RLS migration for a new hospital FK):\n"
        + result.stdout[-1000:]
    )

if not problems:
    # Serial on purpose: the parallel runner hides failures behind a pickling
    # error unless tblib is installed.
    result = run(sys.executable, "manage.py", "test", timeout=280)
    if result.returncode:
        problems.append("Tests failed:\n" + result.stderr[-3000:])

if problems:
    print("Finish gate:\n\n" + "\n\n".join(problems), file=sys.stderr)
    sys.exit(2)
