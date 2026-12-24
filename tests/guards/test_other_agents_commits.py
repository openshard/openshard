"""A file another agent committed during the session is not this agent's work."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from openshard.adapters.claude_hooks import handle_claude_hook

SID = "0f1e2d3c-4b5a-4697-8877-665544332211"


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


def _write(repo: Path, name: str) -> None:
    (repo / name).write_text("x = 1\n", encoding="utf-8")


def test_a_file_only_another_agent_committed_is_not_counted(repo):
    _hook(repo, "SessionStart", source="startup")
    _hook(repo, "UserPromptSubmit", prompt="do the work")
    _write(repo, "mine.py")
    _hook(repo, "PostToolUse", tool_name="Write",
          tool_input={"file_path": str(repo / "mine.py"), "content": "x = 1\n"})
    _write(repo, "theirs.py")
    _git(repo, "add", "theirs.py")
    _git(repo, "commit", "-q", "-m", "Codex change\n\nOpenshard-Agent: Codex")
    _hook(repo, "Stop")
    _hook(repo, "SessionEnd", reason="prompt_input_exit")

    receipt = _receipts(repo)[-1]
    assert receipt["files_created"] + receipt["files_updated"] + receipt["files_deleted"] == 1
    assert "theirs.py" not in [e["target"] for e in receipt["events"] if e["event_type"] == "file.changed"]
