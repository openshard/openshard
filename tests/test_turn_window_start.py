"""A turn whose Receipt opens on a finished tool call still counts the reply that asked for it, once."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openshard.adapters import claude_hooks as ch
from openshard.adapters import claude_turn_receipts as turns
from openshard.adapters import claude_turn_window as window
from openshard.adapters.claude_cross_checkout import SINCE_ATTR, usage_since
from openshard.history.store import load_history
from tests.capture_fixtures import _make_repo

SID = "0f1e2d3c-4b5a-4697-8877-665544332211"
T0 = datetime(2026, 12, 30, 14, 0, 0, tzinfo=UTC)


def _at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _hook_time(seconds: int) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _reply(mid: str, at: float, output: int, *, stop: str = "tool_use") -> dict:
    block = {"type": "tool_use", "id": f"t{mid}"} if stop == "tool_use" else {"type": "text", "text": "done"}
    return {"type": "assistant", "sessionId": SID, "timestamp": _at(at), "message": {
        "id": mid, "model": "claude-opus-5-5", "role": "assistant", "stop_reason": stop, "content": [block],
        "usage": {"input_tokens": 1, "output_tokens": output, "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 0}}}


def _prompt(at: float, text: str = "go on") -> dict:
    return {"type": "user", "timestamp": _at(at), "message": {"role": "user", "content": text}}


def _result(at: float) -> dict:
    return {"type": "user", "timestamp": _at(at), "message": {"role": "user", "content": [{"type": "tool_result"}]}}


def _stopped(at: float) -> dict:
    return {"type": "system", "subtype": "stop_hook_summary", "timestamp": _at(at)}


def _save(path: Path, *records: dict) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def _buf(path: Path, started: int, **more) -> dict:
    return {"receipt_scope": "turn", "started_at": _hook_time(started), "transcript_path": str(path), **more}


def test_two_turns_count_every_reply_once_when_the_second_opens_on_a_tool(tmp_path, monkeypatch):
    monkeypatch.setenv(turns.TURN_RECEIPTS_ENV, "on")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    repo = _make_repo(tmp_path / "repo")
    folder = tmp_path / "claude" / "projects" / "p"
    folder.mkdir(parents=True)
    transcript = folder / f"{SID}.jsonl"

    def hook(event: str, at: int, **fields) -> None:
        monkeypatch.setattr(ch, "_now", lambda: _hook_time(at))
        payload = {"session_id": SID, "cwd": str(repo), "hook_event_name": event, "transcript_path": str(transcript)}
        ch.handle_claude_hook({**payload, **fields}, env={"CLAUDE_PROJECT_DIR": str(repo)})

    def wrote(name: str, at: int) -> None:
        (repo / name).write_text(name, encoding="utf-8")
        hook("PostToolUse", at, tool_name="Write", tool_input={"file_path": str(repo / name)}, tool_response={})

    first = [_prompt(0.2), _reply("m1", 3, 10), _result(5), _reply("m2", 8, 5, stop="end_turn"), _stopped(8.5)]
    hook("SessionStart", 0, source="startup")
    hook("UserPromptSubmit", 0, prompt="add a")
    wrote("a.py", 5)
    _save(transcript, *first)
    hook("Stop", 8)
    # The session slept. Its prompt reached no hook; the first one is the finished tool call.
    second = [_prompt(100), _reply("m3", 104, 200), _result(110)]
    _save(transcript, *first, *second)
    wrote("b.py", 110)
    _save(transcript, *first, *second, _reply("m4", 112, 40, stop="end_turn"), _stopped(112.5))
    hook("Stop", 112)

    entries = load_history(repo / ".openshard" / "runs.jsonl", coerce=False)
    assert [e.get("completion_tokens") for e in entries] == [15, 240]


def test_the_start_moves_back_to_the_running_turns_first_reply(tmp_path):
    path = _save(tmp_path / "t.jsonl", _reply("old", 1, 1), _stopped(2), _prompt(10), _reply("m1", 12.7, 1),
                 _result(20), _reply("m2", 21, 1), _result(30))
    buf = _buf(path, 30)
    assert usage_since(buf) == _hook_time(12)
    assert usage_since({**buf, SINCE_ATTR: _hook_time(15)}) == _hook_time(15)  # the router's start still narrows it
    assert usage_since({**buf, "receipt_scope": "session"}) == _hook_time(30)


@pytest.mark.parametrize("over", [_stopped(20), _reply("x", 20, 1, stop="end_turn"), _prompt(20)])
def test_a_reply_before_the_turn_began_is_never_taken_in(tmp_path, over):
    path = _save(tmp_path / "t.jsonl", _prompt(1), _reply("m1", 12, 1), over)
    assert usage_since(_buf(path, 30)) == _hook_time(30)


def test_the_prompt_that_opened_the_receipt_ends_the_walk_even_in_the_same_second(tmp_path):
    # The turn before was killed while a tool ran: nothing but this prompt says it is over.
    path = _save(tmp_path / "t.jsonl", _prompt(1), _reply("m1", 12, 1), _prompt(30.4))
    assert usage_since(_buf(path, 30)) == _hook_time(30)


def test_unknown_beginnings_change_nothing(tmp_path):
    path = _save(tmp_path / "t.jsonl", _reply("m1", 12, 1), _result(20))
    assert usage_since(_buf(path, 30)) == _hook_time(30)
    assert usage_since(_buf(tmp_path / "missing.jsonl", 30)) == _hook_time(30)


def test_the_previous_receipt_sets_the_floor(tmp_path):
    path = _save(tmp_path / "t.jsonl", _prompt(1), _reply("m1", 12, 1), _result(20))
    for previous, expected in (
        ({"turn_sealed_at": _hook_time(14), "last_activity_at": _hook_time(14)}, 15),
        ({"last_turn_completed_at": _hook_time(5), "last_activity_at": _hook_time(5)}, 12),
        ({"last_turn_completed_at": _hook_time(5), "last_activity_at": _hook_time(9)}, 30),  # swept while working
        ({}, 30),
    ):
        buf = _buf(path, 30)
        window.set_floor(buf, previous, turns.cross_checkout.end_of_second)
        assert usage_since(buf) == _hook_time(expected)


def test_the_answer_is_kept_once_the_transcript_moved_past_the_start(tmp_path):
    path = _save(tmp_path / "t.jsonl", _prompt(10), _reply("m1", 12, 1))
    buf = _buf(path, 30)
    assert usage_since(buf) == _hook_time(12) and window._OPENS_KEY not in buf
    _save(path, _prompt(10), _reply("m1", 12, 1), _result(31))
    assert usage_since(buf) == _hook_time(12) and buf[window._OPENS_KEY] == _hook_time(12)


def test_lines_are_read_backwards_whole_across_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(window, "_BLOCK_BYTES", 7)
    path = tmp_path / "t"
    path.write_bytes(b"first line\nx\n\na much longer third line\nend")
    with path.open("rb") as fh:
        assert list(window._lines_backwards(fh)) == [b"end", b"a much longer third line", b"", b"x", b"first line"]
