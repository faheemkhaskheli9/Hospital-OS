"""PostToolUse hook: syntax-check a Python file right after Claude edits it.

Exit 2 sends the error back to Claude so it fixes it before moving on.
Deeper checks (migrations, tests) run once, in finish_gate.py.
"""

import json
import os
import py_compile
import sys

data = json.load(sys.stdin)
path = (data.get("tool_input") or {}).get("file_path", "")
if not path.endswith(".py") or not os.path.exists(path):
    sys.exit(0)

try:
    py_compile.compile(path, doraise=True)
except py_compile.PyCompileError as exc:
    print(f"Syntax error in {path}:\n{exc.msg}", file=sys.stderr)
    sys.exit(2)
