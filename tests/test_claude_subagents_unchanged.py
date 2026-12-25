"""A subagent transcript is parsed again only when its bytes changed, and always then."""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from openshard.adapters import claude_subagents as cs

SINCE = "2099-01-01T00:00:00Z"


def _call(mid: str, *, out: int = 10, second: int = 1, text: str = "x") -> str:
    return json.dumps({"type": "assistant", "timestamp": f"2099-01-01T00:00:{second:02d}Z", "message": {
        "id": mid, "model": "claude-sonnet-5-5", "content": [
            {"type": "tool_use", "id": f"toolu_{mid}", "name": "Bash", "input": {}}, {"type": "text", "text": text}],
        "usage": {"input_tokens": 2, "output_tokens": out, "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 0}}}) + "\n"


@pytest.fixture
def main(tmp_path: Path) -> Path:
    path = tmp_path / "session.jsonl"
    path.write_text("")
    (tmp_path / "session" / "subagents").mkdir(parents=True)
    _file(path, "a").write_text(_call("a1") + _call("a2", second=2))
    _file(path, "b").write_text(_call("b1", out=5))
    return path


def _file(main: Path, agent: str) -> Path:
    return main.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"


def _runs(main: Path, **window) -> list[dict]:
    edges = [{"agent_id": a, "stopped": True} for a in "ab"]
    return cs.subagent_runs(edges, main, **{"since": SINCE, "until": None, **window})


def _afresh(main: Path, **window) -> list[dict]:
    cs._kept.clear()
    return _runs(main, **window)


@pytest.fixture
def parsed(monkeypatch) -> list[tuple[str, str]]:
    """Every (reader, file) that was parsed."""
    seen: list[tuple[str, str]] = []
    for name in ("_activity", "_usage"):
        def reader(file, since, until, _name=name, _real=getattr(cs, name)):
            seen.append((_name, file.name))
            return _real(file, since, until)

        monkeypatch.setattr(cs, name, reader)
    return seen


def test_unchanged_transcripts_are_not_parsed_again(main, parsed):
    first = _runs(main)
    assert len(parsed) == 4
    parsed.clear()
    assert _runs(main) == first
    assert parsed == []
    with _file(main, "b").open("a") as handle:
        handle.write(_call("b2", second=9))
    assert [r["tool_calls"] for r in _runs(main)] == [2, 2]
    assert parsed == [("_activity", "agent-b.jsonl"), ("_usage", "agent-b.jsonl")]


def _rewrite(change: Callable[[bytes], bytes]) -> Callable[[Path], None]:
    """Change the bytes in place and put the old modification time back."""
    def apply(file: Path) -> None:
        stat, data = file.stat(), file.read_bytes()
        with file.open("r+b") as handle:
            handle.write(change(data))
            handle.truncate()
        os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    return apply


def _replace(file: Path) -> None:
    other = file.with_name("other")
    other.write_text(_call("z1", out=99, second=3) + _call("z2", second=4))
    os.replace(other, file)


CHANGES: dict[str, Callable[[Path], None]] = {
    "appended": lambda f: f.write_bytes(f.read_bytes() + _call("a3", second=7).encode()),
    "same size, same time": _rewrite(lambda d: d.replace(b'"output_tokens": 10', b'"output_tokens": 77')),
    "truncated": _rewrite(lambda d: d.splitlines(keepends=True)[0]),
    "cut inside a line": _rewrite(lambda d: d[:-20]),
    "replaced": _replace,
    "emptied": lambda f: f.write_text(""),
    "malformed": lambda f: f.write_bytes(b"{nope\n\n[1]\n\xff\xfe\n" + f.read_bytes() + _call("a3").encode()),
    "malformed counter": _rewrite(lambda d: d.replace(b'"output_tokens": 10', b'"output_tokens": -1')),
    "deleted": lambda f: f.unlink(),
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_changed_transcript_reads_as_if_for_the_first_time(main, change):
    before = _runs(main)
    CHANGES[change](_file(main, "a"))
    after = _runs(main)
    assert after != before
    assert after == _afresh(main)
    assert after[1] == before[1]


def test_a_different_window_is_read_again(main):
    _runs(main)
    for window in ({"until": "2099-01-01T00:00:02Z"}, {"since": "2099-01-01T00:00:02Z"},
                   {"usage_elsewhere": "elsewhere"}, {}):
        assert _runs(main, **window) == _afresh(main, **window)


def test_a_write_during_the_read_is_not_remembered_as_the_older_bytes(main, monkeypatch):
    file, real = _file(main, "a"), cs._activity
    original = file.read_bytes()

    def activity(path, since, until):
        if path == file and path.read_bytes() == original:
            with path.open("a") as handle:
                handle.write(_call("a3", second=7))
        return real(path, since, until)

    monkeypatch.setattr(cs, "_activity", activity)
    assert _runs(main)[0]["tool_calls"] == 3
    monkeypatch.undo()
    file.write_bytes(original)
    assert _runs(main)[0]["tool_calls"] == 2


def test_a_transcript_that_could_not_be_read_is_tried_again(main, monkeypatch):
    monkeypatch.setattr(cs, "_usage", lambda *_: None)
    assert _runs(main)[0]["tokens"] is None
    monkeypatch.undo()
    assert _runs(main)[0]["tokens"]["output_tokens"] == 20


def test_what_is_remembered_is_bounded_and_holds_no_content(main, monkeypatch):
    _file(main, "a").write_text(_call("a1", text="PRIVATE REPLY"))
    monkeypatch.setattr(cs, "_MAX_KEPT_FILES", 1)
    _afresh(main)
    assert list(cs._kept) == [str(_file(main, "b"))]
    monkeypatch.undo()
    _afresh(main)
    assert len(cs._kept) == 2 and "PRIVATE" not in repr(cs._kept)


def test_users_of_a_remembered_transcript_never_change_it(main):
    _runs(main)
    before = repr(cs._kept)
    for run in _runs(main):
        run["tokens"]["output_tokens"] = -1
        run["models"].append("x")
    assert repr(cs._kept) == before
