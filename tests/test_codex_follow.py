"""A Codex session opened above its repositories is recorded in each one it works in."""

from __future__ import annotations

import io
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from openshard.adapters import claude_user_hooks as uh
from openshard.adapters import codex_follow
from openshard.adapters import codex_user_hooks as cu
from tests.capture_fixtures import (
    _lines,
    _make_repo,
    _wait_for,
    capture_env,  # noqa: F401 - fixture
    service,  # noqa: F401 - fixture
)

SID = "01a2c268-ba02-7060-a80f-3bbe8c131648"
GIT = ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid"]


@pytest.fixture
def parent(tmp_path: Path) -> Path:
    folder = tmp_path / "work"
    _make_repo(folder / "r1")
    _make_repo(folder / "r2")
    return folder


def _send(parent: Path, event: str, env=None, **fields) -> str:
    raw = json.dumps({"hook_event_name": event, "session_id": SID, "cwd": str(parent), "model": "gpt-6.3", **fields})
    return cu.run_codex_user_hook(io.BytesIO(raw.encode()), env=env or dict(os.environ))


def _tool(parent: Path, command: str, env=None, name: str = "Bash") -> str:
    return _send(parent, "PostToolUse", env, tool_name=name, tool_input={"command": command}, tool_response="")


@pytest.fixture
def delivered(monkeypatch) -> list[tuple[str, str, dict]]:
    """``(repository, event, payload)`` for everything handed to the capture service."""
    got: list[tuple[str, str, dict]] = []

    def take(stream, *, env, event_override, agent, spawn):
        data = json.loads(stream.read())
        assert agent == "codex"
        got.append((Path(env["CLAUDE_PROJECT_DIR"]).name, data["hook_event_name"], data))
        return "forwarded"

    monkeypatch.setattr("openshard.adapters.claude_capture_client.run_hook_via_service", take)
    return got


def _state_files() -> list[Path]:
    return list((Path(os.environ["OPENSHARD_HOME"]) / uh.FOLLOW_DIRNAME).glob("*.json"))


def test_the_first_repository_gets_the_start_and_prompt_and_counts_the_tokens(parent, delivered):
    _send(parent, "SessionStart", source="startup", transcript_path="/t.jsonl")
    _send(parent, "UserPromptSubmit", prompt="do it", transcript_path="/t.jsonl")
    assert delivered == []
    _tool(parent, "cd r1 && make")
    _tool(parent, "cd r2 && make")
    _send(parent, "Stop", transcript_path="/t.jsonl")
    assert [(r, e) for r, e, _ in delivered] == [
        ("r1", "SessionStart"), ("r1", "UserPromptSubmit"), ("r1", "PostToolUse"),
        ("r2", "SessionStart"), ("r2", "UserPromptSubmit"), ("r2", "PostToolUse"),
        ("r1", "Stop"), ("r2", "Stop"),
    ]
    assert {r for r, _, d in delivered if d.get("openshard_usage_elsewhere")} == {"r2"}
    late = [d for _, e, d in delivered if e in ("SessionStart", "UserPromptSubmit")]
    assert all("transcript_path" not in d and d["openshard_observed_at"] for d in late)
    _send(parent, "SessionEnd")
    assert _state_files() == []


def test_a_patch_names_the_repository_it_edits(parent, delivered):
    _send(parent, "UserPromptSubmit", prompt="do it")
    _tool(parent, "*** Begin Patch\n*** Update File: r2/a.py\n+x\n*** End Patch", name="apply_patch")
    assert {r for r, _, _ in delivered} == {"r2"}


def test_an_end_that_overtakes_the_last_tool_is_delivered_after_it(parent, delivered):
    _send(parent, "UserPromptSubmit", prompt="do it")
    _send(parent, "Stop")
    _tool(parent, "cd r1 && make")
    assert [e for _, e, _ in delivered] == ["UserPromptSubmit", "PostToolUse", "Stop"]


def test_only_the_current_prompt_opens_a_repository(parent, delivered):
    _send(parent, "UserPromptSubmit", prompt="just a question")
    _send(parent, "Stop")
    _send(parent, "UserPromptSubmit", prompt="do it")
    _tool(parent, "cd r1 && make")
    assert [d["prompt"] for _, e, d in delivered if e == "UserPromptSubmit"] == ["do it"]
    assert "Stop" not in [e for _, e, _ in delivered]


def test_work_outside_every_repository_and_a_tool_after_the_end_record_nothing(parent, delivered, monkeypatch):
    monkeypatch.setattr(codex_follow, "_LAST_TOOL_SECONDS", 0)
    _send(parent, "UserPromptSubmit", prompt="look around")
    _tool(parent, "ls")
    _send(parent, "SessionEnd")
    _tool(parent, "cd r1 && make")
    assert delivered == [] and _state_files() == []


def test_a_failed_delivery_is_tried_again_with_the_next_tool(parent, delivered, monkeypatch):
    _send(parent, "UserPromptSubmit", prompt="do it")
    with monkeypatch.context() as m:
        m.setattr("openshard.adapters.claude_capture_client.run_hook_via_service", lambda *a, **k: "error")
        _tool(parent, "cd r1 && make")
    _tool(parent, "cd r1 && make test")
    assert [e for _, e, _ in delivered] == ["UserPromptSubmit", "PostToolUse"]


def test_receipts_hold_the_sessions_own_files_and_not_older_ones(parent, service):  # noqa: F811
    env = service.env
    old = parent / "r1" / "old.txt"
    old.write_text("mine\n", encoding="utf-8")
    an_hour_ago = time.time() - 3600
    os.utime(old, (an_hour_ago, an_hour_ago))
    _send(parent, "SessionStart", env, source="startup")
    _send(parent, "UserPromptSubmit", env, prompt="add a file and commit another")
    r1 = parent / "r1"
    (r1 / "new.txt").write_text("codex\n", encoding="utf-8")
    assert _tool(parent, "cd r1 && echo codex > new.txt", env).count("forwarded") == 3
    subprocess.run([*GIT, "commit", "-q", "--allow-empty", "-m", "Elsewhere"], cwd=parent / "r2", check=True)
    _tool(parent, "cd r2 && git commit --allow-empty -m Elsewhere", env)
    _send(parent, "Stop", env)
    _send(parent, "SessionEnd", env)
    assert _wait_for(lambda: all(_lines(r) and _lines(r)[-1]["capture"]["tool_call_count"] == 1 for r in (r1, parent / "r2")))
    first, second = _lines(r1)[-1], _lines(parent / "r2")[-1]
    files = {f["path"]: f["pre_existing"] for f in first["files_detail"]}
    assert files.get("new.txt") is False and files.get("old.txt", True) is True
    assert first["capture"]["tool_call_count"] == second["capture"]["tool_call_count"] == 1
    assert second["capture"]["tokens_not_recorded_reason"] == "workspace_usage_attributed_to_other_repository"
