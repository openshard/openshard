"""Codex's session file is parsed once per line while it only grows, and from the start after any other change."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from openshard.adapters import codex_turn
from tests.test_codex_turns import HELPER, SID, Rollout

COMMANDS = {f"call-{n}": {"at": "2026-12-23T10:00:00Z", "check": None} for n in range(9)}


def _refresh(rollout: Rollout, *turns: str) -> dict:
    buf = {"agent": "codex", "codex_turns": list(turns), "codex_commands": COMMANDS}
    codex_turn.refresh(buf, rollout.path, SID)
    buf.pop("codex_marker", None)  # names the file's times
    return buf


def _same_as_afresh(rollout: Rollout, *turns: str) -> dict:
    """What a reader that remembers says, checked against one that remembers nothing."""
    turns = turns or ("t1",)
    kept = _refresh(rollout, *turns)
    held = dict(codex_turn._kept)
    codex_turn._kept.clear()
    assert kept == _refresh(rollout, *turns)
    codex_turn._kept.clear()
    codex_turn._kept.update(held)  # the next step goes on from what was remembered
    return kept


def _raw(rollout: Rollout, data: bytes) -> None:
    with rollout.path.open("ab") as handle:
        handle.write(data)


def _record(kind: str, payload: dict) -> bytes:
    return json.dumps({"timestamp": "2026-12-23T10:00:30.000Z", "type": kind, "payload": payload}).encode()


def _started(tmp_path: Path) -> Rollout:
    rollout = Rollout(tmp_path)
    rollout.turn("t1")
    rollout.request("t1", "a")
    rollout.ran("call-1", 1)
    return rollout


@pytest.fixture
def parsed(monkeypatch) -> list[bytes]:
    """Every line of a session file that was parsed (``_belongs`` reads first lines on its own)."""
    seen: list[bytes] = []
    real = json.loads

    class Counting:
        @staticmethod
        def loads(raw):
            seen.append(raw)
            return real(raw)

        dumps = staticmethod(json.dumps)

    monkeypatch.setattr(codex_turn, "json", Counting)
    return seen


def test_only_new_lines_are_parsed(tmp_path, parsed):
    rollout = _started(tmp_path)
    assert _refresh(rollout, "t1")["transcript_usage"]["messages"] == 1
    assert len(parsed) == 4
    parsed.clear()
    rollout.request("t1", "b")
    rollout.ran("call-2", 0)
    assert _refresh(rollout, "t1")["transcript_usage"]["messages"] == 2
    assert len(parsed) == 2


def test_a_growing_session_reads_the_same_at_every_step(tmp_path):
    rollout, helper = _started(tmp_path), None
    whole = _record("token_usage_record", {"root_turn_id": "t1", "response_id": "torn", "model": "gpt-6.2-sol",
                                           "usage": {"input_tokens": 7, "cached_input_tokens": 0, "output_tokens": 1}})
    steps = [
        lambda: None,
        lambda: rollout.turn("t2", effort="low"),
        lambda: rollout.request("t2", "b"),
        lambda: rollout.request("t2", "b"),  # a response repeated
        lambda: _raw(rollout, b"\n\n{\"token_usage_record\" nope\n[\"turn_context\"]\n\xff\"turn_context\"\n"),
        lambda: _raw(rollout, _record("token_usage_record", {"root_turn_id": "t1", "usage": None}) + b"\n"),
        lambda: _raw(rollout, _record("event_msg", {"type": "CommandExecution", "item": "text"}) + b"\n"),
        lambda: _raw(rollout, _record("other", {"id": "turn_context", "type": "turn_context"}) + b"\n"),
        lambda: _raw(rollout, _record("turn_context", {"turn_id": "t1", "pad": "x" * 2_000_001}) + b"\n"),
        lambda: _raw(rollout, whole[:40]),  # caught being written
        lambda: _raw(rollout, whole[40:]),  # all there but its newline: it counts already
        lambda: _raw(rollout, b"\n"),
        lambda: rollout.ran("call-1", 0),
        lambda: rollout.ran("call-3", 2),
    ]
    messages = []
    for step in steps:
        step()
        buf = _same_as_afresh(rollout, "t1", "t2")
        messages.append(buf["transcript_usage"]["messages"])
    assert messages[8:12] == [2, 2, 3, 3]
    assert buf["command_failure_count"] == 1
    helper = Rollout(tmp_path, HELPER, clock="10-00-05")
    for response in ("a", "helper-1", "helper-2"):
        helper.request("t1", response)
        buf = _same_as_afresh(rollout, "t1", "t2")
    assert buf["transcript_usage"]["messages"] == 5


def _in_place(rollout: Rollout, change) -> None:
    stat, data = rollout.path.stat(), rollout.path.read_bytes()
    with rollout.path.open("r+b") as handle:
        handle.write(change(data))
        handle.truncate()
    os.utime(rollout.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


def _longer(rollout: Rollout) -> None:
    """Rewritten before what was read, and grown in the same moment: size and time look like an append."""
    rollout.request("t1", "c")
    _in_place(rollout, lambda d: d.replace(b'"output_tokens": 100', b'"output_tokens": 700', 1))


def _replace(rollout: Rollout) -> None:
    lines = rollout.path.read_bytes().splitlines(keepends=True)
    other = rollout.path.with_name("other")
    other.write_bytes(b"".join([lines[0], *lines[2:], *lines[2:4]]).replace(b'"a"', b'"z"'))
    os.replace(other, rollout.path)


CHANGES = {
    "same size": lambda r: _in_place(r, lambda d: d.replace(b'"output_tokens": 100', b'"output_tokens": 700')),
    "rewritten and longer": _longer,
    "truncated": lambda r: _in_place(r, lambda d: b"".join(d.splitlines(keepends=True)[:-2])),
    "cut inside a line": lambda r: _in_place(r, lambda d: d[:-9]),
    "replaced": _replace,
}


@pytest.mark.parametrize("change", CHANGES)
def test_any_other_change_is_read_from_the_start(tmp_path, change):
    rollout = _started(tmp_path)
    rollout.request("t1", "b")
    before = _same_as_afresh(rollout)
    CHANGES[change](rollout)
    after = codex_turn.read_turns(rollout.path, SID, {"codex_turns": ["t1"]}, COMMANDS)
    codex_turn._kept.clear()
    assert after == codex_turn.read_turns(rollout.path, SID, {"codex_turns": ["t1"]}, COMMANDS)
    assert (after["usage"], after["exits"]) != (before["transcript_usage"], {"call-1": 1})
    rollout.request("t1", "later")
    _same_as_afresh(rollout)


def test_a_file_that_went_away_and_came_back_as_another_session_is_not_read(tmp_path):
    rollout = _started(tmp_path)
    _same_as_afresh(rollout)
    data = rollout.path.read_bytes()
    rollout.path.unlink()
    assert codex_turn.read_turns(rollout.path, SID, {"codex_turns": ["t1"]}) is None
    rollout.path.write_bytes(data.replace(SID.encode(), HELPER.encode()))
    assert codex_turn.read_turns(rollout.path, SID, {"codex_turns": ["t1"]}) is None


def test_what_is_remembered_is_bounded(tmp_path, monkeypatch):
    main, helper = _started(tmp_path), Rollout(tmp_path, HELPER, clock="10-00-05")
    helper.request("t1", "h")
    codex_turn._kept.clear()
    expected = _refresh(main, "t1")
    assert len(codex_turn._kept) == 2
    for name, limit, held in (("_MAX_KEPT_FILES", 1, 1), ("_MAX_KEPT_LINES", 5, 1), ("_MAX_KEPT_LINES", 1, 0)):
        with monkeypatch.context() as patch:
            patch.setattr(codex_turn, name, limit)
            codex_turn._kept.clear()
            for _ in range(2):
                assert _refresh(main, "t1") == expected
            assert len(codex_turn._kept) == held


def test_no_command_output_or_prompt_is_remembered(tmp_path):
    rollout = _started(tmp_path)
    _raw(rollout, _record("event_msg", {"type": "item_completed", "text": "PRIVATE", "item": {
        "type": "CommandExecution", "id": "call-4", "command": "PRIVATE", "aggregated_output": "PRIVATE",
        "exit_code": 0}}) + b"\n")
    _raw(rollout, _record("turn_context", {"turn_id": "t1", "user_instructions": "PRIVATE"}) + b"\n")
    _raw(rollout, _record("session_meta", {"id": SID, "instructions": "PRIVATE"}) + b"\n")
    _refresh(rollout, "t1")
    assert "call-4" in repr(codex_turn._kept) and "PRIVATE" not in repr(codex_turn._kept)


def test_folds_on_several_threads_agree(tmp_path):
    rollout = _started(tmp_path)
    for n in range(40):
        rollout.request("t1", f"r{n}")
    codex_turn._kept.clear()
    expected, results = _refresh(rollout, "t1"), []

    def fold() -> None:
        for _ in range(20):
            results.append(_refresh(rollout, "t1"))

    threads = [threading.Thread(target=fold) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 80 and all(r == expected for r in results)
