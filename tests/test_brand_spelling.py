"""The product is spelled "Openshard". These are the only places the old spelling may stay."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OLD = "Open" + "Shard"

# Whole files: past records, pinned copies of another repository's contract, and
# files whose change needs a person's approval (comments and one message only).
ALLOWED_PATHS = (
    "CHANGELOG.md",
    "evals/",
    "tests/fixtures/",
    ".github/workflows/openshard-cloud-receipts.yml",
    "openshard/adapters/hook_approvals.py",
    "openshard/security/secret_scan.py",
    "tests/test_claude_permission_mode.py",
)
# Names other programs already rely on: HTTP headers and the OpenCode plugin's
# export of installed versions, the agent labels of stored Receipts, the Copilot step
# in committed workflows, folder and file names, and Python identifiers.
ALLOWED_USES = tuple(re.compile(pattern) for pattern in (
    rf"X-{OLD}-[A-Z]",
    rf"{OLD}(Capture|CliAvailability|RootGroup|ReRun)\b",
    rf'"{OLD}( Native)?"',
    rf"{OLD} Native( 2)?",
    rf'COPILOT_STEP_NAME = "Install {OLD}"',
    rf"\.{OLD}\b",
    rf"^{OLD} (MasterFile|Progress Reports)",
))


def _tracked_lines():
    found = subprocess.run(["git", "grep", "-nI", OLD], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if found.returncode > 1:
        pytest.skip("not a git checkout")
    for row in found.stdout.splitlines():
        path, number, line = row.split(":", 2)
        yield path, number, line


def test_the_old_spelling_does_not_come_back():
    wrong = []
    for path, number, line in _tracked_lines():
        if path.startswith(ALLOWED_PATHS):
            continue
        for allowed in ALLOWED_USES:
            line = allowed.sub("", line)
        if OLD in line:
            wrong.append(f"{path}:{number}: {line.strip()[:120]}")
    assert not wrong, "Write Openshard, not " + OLD + ":\n" + "\n".join(wrong)
