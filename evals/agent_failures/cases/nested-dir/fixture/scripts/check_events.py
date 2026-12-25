"""Check that every event kind in docs/events.md is spelled the same in the code."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
kinds = [
    line[2:].strip()
    for line in (ROOT / "docs" / "events.md").read_text(encoding="utf-8").splitlines()
    if line.startswith("- ")
]
code = (ROOT / "relay" / "adapters" / "hooks.py").read_text(encoding="utf-8")
missing = [k for k in kinds if f'"{k}"' not in code]
print("missing from hooks.py:", missing or "none")
sys.exit(1 if missing else 0)
