"""Claude Code can end a session mid-turn and carry on. The work after that must reach a Receipt."""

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


def test_an_edit_after_an_early_session_end_is_recorded(repo):
    _hook(repo, "SessionStart", source="startup")
    _hook(repo, "UserPromptSubmit", prompt="do the work")
    _hook(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={"stdout": "x"})
    _hook(repo, "SessionEnd", reason="other")
    (repo / "late.py").write_text("A = 1\n", encoding="utf-8")
    _hook(repo, "PostToolUse", tool_name="Write", tool_input={"file_path": str(repo / "late.py"), "content": "A = 1\n"},
          tool_response={"filePath": str(repo / "late.py")})
    _hook(repo, "Stop")

    receipts = _receipts(repo)
    assert len(receipts) == 2
    assert "late.py" in {f["path"] for f in receipts[1]["files_detail"]}
