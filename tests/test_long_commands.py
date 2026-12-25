"""Commits, checks and the safety class are found at the end of a long command.

Agents write a whole file with a heredoc and end the same command with ``git
commit`` or ``pytest``. Commands used to be cut to 4,000 characters before
anything was read from them, so that end was missing from the Receipt.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openshard.adapters import claude_hooks, command_reading
from openshard.adapters.command_reading import MAX_COMMAND_CHARS, UNREAD_DETAIL, writes_git
from openshard.history.capture_completeness import may_hide_tool_events
from openshard.verification.check_command import (
    UNATTRIBUTED_NOT_LAST,
    _strip_herestrings,
    classify_check_commands,
)
from tests.test_antigravity_capture import _tool as antigravity_tool
from tests.test_grok_build_capture import _tool as grok_tool
from tests.test_hermes_capture import _tool as hermes_tool
from tests.test_receipt_branch_switch import _bash, _finish, _git, _run

MARKER = "only-in-the-long-file"


def _long(end: str, size: int = 9_000) -> str:
    body = "".join(f"line {i} {MARKER}\n" for i in range(size // 30))
    return f"cat > notes.md <<'EOF'\n{body}EOF\n{end}"


def _claude(repo: Path, command: str, **fields) -> dict:
    return {"hook_event_name": "PostToolUse", "session_id": "s-1", "cwd": str(repo), "tool_name": "Bash",
            "tool_input": {"command": command}, "tool_response": {"stdout": "", "interrupted": False}, **fields}


AGENTS = {
    "claude_code": (_claude, None),
    "opencode": (lambda repo, c: {"event": "tool.execute.after", "session_id": "s-1", "directory": str(repo),
                                  "worktree": str(repo), "tool": "bash", "command": c}, None),
    "hermes": (lambda repo, c: hermes_tool(repo, "terminal", {"command": c}), None),
    "antigravity": (lambda repo, c: antigravity_tool(repo, "run_command", {"CommandLine": c}, error=""), "PostToolUse"),
    "grok_build": (lambda repo, c: grok_tool(repo, "PostToolUse", "run_terminal_command", {"command": c}), "PostToolUse"),
}


def _reduced(repo: Path, command: str, agent: str = "claude_code"):
    document, event = AGENTS[agent]
    payload = claude_hooks.extract_agent_payload(document(repo, command), agent=agent, event_override=event)
    return claude_hooks.reduce_hook_payload(payload, repo)


@pytest.mark.parametrize("agent", AGENTS)
def test_the_end_of_a_long_command_is_read_for_every_agent(repo, agent):
    commit = _reduced(repo, _long("git add notes.md && git commit -m done"), agent)
    assert commit.git_write is True
    assert commit.command_safety == _reduced(repo, "git add notes.md && git commit -m done", agent).command_safety == "blocked"
    check = _reduced(repo, _long("python -m pytest -q"), agent)
    assert check.command_kind == "test"
    assert [c["kind"] for c in check.check_commands] == ["test"]
    assert commit.command_unread is None and check.command_unread is None


def test_a_commit_and_a_check_after_a_long_file_are_on_the_receipt(repo):
    _run(repo, "SessionStart", source="startup")
    _run(repo, "UserPromptSubmit", prompt="Write the notes")
    (repo / "notes.md").write_text("notes\n", encoding="utf-8")
    _git(repo, "add", "notes.md")
    _bash(repo, _long("git add notes.md && git commit -q -m notes"), "commit", "-q", "-m", "notes")
    _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": _long("python -m pytest -q")},
         tool_response={"stdout": "", "interrupted": False})
    entry = _finish(repo)

    assert entry["session_commits"]["shas"] == [_git(repo, "rev-parse", "HEAD")]
    assert [(c["kind"], c["status"]) for c in entry["verification"]["checks"]] == [("test", "passed")]
    assert UNREAD_DETAIL not in json.dumps(entry)
    # Only the short, scrubbed excerpt is stored, as before.
    assert max(len(e["action"]) for e in entry["events"]) < 200


def test_a_long_command_stores_no_more_than_before(repo):
    queued = _reduced(repo, _long("python -m pytest -q && git commit -m done")).to_dict()
    assert len(json.dumps(queued)) < 1_000
    assert len(queued["command_action"]) <= 132


def test_two_checks_after_the_same_long_file_are_not_the_same_check(repo):
    first, again, other = (_reduced(repo, _long(f"python -m pytest tests/{t}.py")) for t in ("a", "a", "b"))
    assert first.command_key == again.command_key != other.command_key


def test_a_command_too_long_to_read_says_so_and_claims_no_outcome(repo):
    command = "python -m pytest -q\n" + _long("git commit -m done", MAX_COMMAND_CHARS + 1_000)
    reduced = _reduced(repo, command)
    assert reduced.command_unread is True and reduced.git_write is False
    assert [c["unattributed"] for c in reduced.check_commands] == [UNATTRIBUTED_NOT_LAST]
    assert claude_hooks.ReducedHookPayload.from_dict(reduced.to_dict()).command_unread is True

    _run(repo, "SessionStart", source="startup")
    _run(repo, "UserPromptSubmit", prompt="Write the notes")
    for _ in range(2):
        _run(repo, "PostToolUse", tool_name="Bash", tool_input={"command": command},
             tool_response={"stdout": "5 passed in 0.1s", "interrupted": False})
    entry = _finish(repo)
    completeness = entry["capture"]["completeness"]
    assert completeness["status"] == "incomplete"
    assert [r["detail"] for r in completeness["reasons"]] == [UNREAD_DETAIL]
    assert may_hide_tool_events(completeness["reasons"])
    assert {c["status"] for c in entry["verification"]["checks"]} == {"unknown"}


def test_too_much_text_outside_a_heredoc_is_reported_too(repo):
    reduced = _reduced(repo, "python -c '" + "x = 1\n" * 5_000 + "'\npython -m pytest -q")
    assert reduced.command_unread is True and reduced.check_commands is None


@pytest.mark.parametrize(("command", "expected"), [
    ("git commit -m x", True), ("git -C sub cherry-pick abc", True), ("git status; echo commit", False),
    ("git log && git merge main", True), ("legit commit", False), ("commit git", False), ("", False), (None, False),
])
def test_writes_git(command, expected):
    assert writes_git(command) is expected


def test_commands_with_no_match_are_read_in_one_pass(monkeypatch):
    """Both used to rescan the rest of the text from every candidate."""
    assert writes_git("git " * 30_000) is False
    text = "@'\n" * 40_000
    assert _strip_herestrings(text) == text
    assert command_reading.read_command(text) == (text, True)


def test_herestrings_are_still_dropped():
    command = "$a = @'\nnpm test\n'@\nSet-Content x $a\npython -m pytest -q"
    assert [c.segment for c in classify_check_commands(command, shell="powershell")] == ["python -m pytest -q"]
