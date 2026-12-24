"""Vitest can pass every test and still fail the run. Piped through tail, only its summary says so."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from openshard.adapters.claude_hooks import handle_claude_hook

SID = "0f1e2d3c-4b5a-4697-8877-665544332211"
SUMMARY = """
 Test Files  1 passed (1)
      Tests  2 passed (2)
     Errors  1 error
   Start at  01:39:09
   Duration  258ms (transform 44%, tests 28%, import 22%, worker 6%)
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=repo,
                          check=True, capture_output=True, text=True).stdout.strip()


def _hook(repo: Path, event: str, **fields) -> None:
    payload = {"session_id": SID, "cwd": str(repo), "hook_event_name": event, **fields}
    assert handle_claude_hook(payload, env={"CLAUDE_PROJECT_DIR": str(repo)}).action != "error"


def _receipts(repo: Path) -> list[dict]:
    lines = (repo / ".openshard" / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "commit", "-q", "--allow-empty", "-m", "init")
    return root


def test_a_piped_vitest_run_with_an_unhandled_error_is_failed(repo):
    _hook(repo, "UserPromptSubmit", prompt="fix the chart")
    _hook(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "npx vitest run 2>&1 | tail -8"},
          tool_response={"stdout": SUMMARY, "interrupted": False})
    _hook(repo, "Stop")
    verification = _receipts(repo)[-1]["verification"]
    assert (verification["status"], verification["checks_failed"]) == ("failed", 1)
