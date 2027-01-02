"""What filled the agent's context window (``adapters/context_parts.py``): parts that add up to the agent's own count, or none."""

from __future__ import annotations

import pytest

from openshard.adapters import context_window
from openshard.adapters.claude_transcript_usage import (
    _new_transcript_state,
    _read_transcript_increment,
)
from openshard.history.context_window import context_window_block
from openshard.sync.envelope import without_rejected


class Transcript:
    def __init__(self, path) -> None:
        self.path, self.state, self.calls = path, _new_transcript_state(None), 0

    def write(self, record: dict) -> None:
        import json

        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"timestamp": "2027-01-01T10:00:00Z", **record}) + "\n")

    def reply(self, mid: str, carried: int, output: int = 10, *tools: str, **more) -> list[str]:
        ids = [f"{mid}-{i}" for i in range(len(tools))]
        for content in [[{"type": "text", "text": "ok"}], *([{"type": "tool_use", "id": i, "name": t, "input": {}}] for i, t in zip(ids, tools, strict=True))]:
            self.write({"type": "assistant", **more, "message": {"id": mid, "model": "claude-opus-5-5", "content": content, "usage": {
                "input_tokens": carried, "output_tokens": output, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}})
        return ids

    def result(self, call: str, text: object, **more) -> None:
        self.write({"type": "user", **more, "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call, "content": text}]}})

    def made_of(self) -> dict | None:
        assert _read_transcript_increment(self.state, [self.path])
        capture = context_window.stamp({}, "claude_code", {"context": self.state["context"]}, None)
        return (context_window_block({"capture": capture}) or {}).get("made_of")


@pytest.fixture
def log(tmp_path) -> Transcript:
    return Transcript(tmp_path / "s.jsonl")


def test_each_addition_is_the_growth_it_caused(log):
    (read,) = log.reply("m1", 20_000, 100, "Read")
    log.result(read, "x" * 4_000)
    (ran,) = log.reply("m2", 21_600, 50, "Bash")
    log.result(ran, "y" * 900)
    log.reply("m3", 22_000, 30)
    log.write({"type": "user", "message": {"role": "user", "content": "now the other one"}})
    log.reply("m4", 22_036, 5)
    assert log.made_of() == {"already_there": 20_000, "commands": 350, "files": 1_500, "messages": 6, "replies": 180}


def test_things_added_together_are_split_by_length_and_say_so(log):
    a, b = log.reply("m1", 1_000, 0, "Read", "mcp__github__get")
    log.result(a, "x" * 3_000)
    log.result(b, [{"type": "text", "text": "y" * 1_000}])
    log.reply("m2", 3_000)
    assert log.made_of() == {"already_there": 1_000, "connectors": 500, "files": 1_500, "split_by_size": 2_000}


def test_growth_their_lengths_cannot_explain_is_other(log):
    a, b = log.reply("m1", 1_000, 0, "Read", "Bash")
    log.result(a, [{"type": "image", "source": {"data": "A" * 9_000}}])
    log.result(b, "done")
    log.reply("m2", 9_000)
    assert log.made_of() == {"already_there": 1_000, "other": 8_000}


def test_a_summary_starts_it_again(log):
    (read,) = log.reply("m1", 90_000, 0, "Read")
    log.result(read, "x" * 4_000)
    log.reply("m2", 92_000, 0)
    log.write({"type": "system", "subtype": "compact_boundary"})
    log.write({"type": "user", "message": {"role": "user", "content": "summary " * 500}})
    (ran,) = log.reply("m3", 12_000, 40, "Bash")
    log.result(ran, "z" * 200)
    log.reply("m4", 12_100)
    assert log.made_of() == {"already_there": 12_000, "commands": 60, "replies": 40}


def test_a_request_that_carried_less_starts_it_again(log):
    log.reply("m1", 50_000)
    log.reply("m2", 8_000)
    assert log.made_of() == {"already_there": 8_000}


def test_a_helpers_lines_are_left_out(log):
    (helper,) = log.reply("m1", 1_000, 0, "Agent")
    (inner,) = log.reply("s1", 700_000, 0, "Read", isSidechain=True)
    log.result(inner, "x" * 9_000, isSidechain=True)
    log.result(helper, "r" * 300)
    log.reply("m2", 1_100)
    assert log.made_of() == {"already_there": 1_000, "helpers": 100}


def test_it_reads_the_same_in_pieces(log):
    (read,) = log.reply("m1", 1_000, 0, "Read")
    log.made_of()
    log.result(read, "x" * 600)
    log.made_of()
    log.reply("m2", 1_300)
    assert log.made_of() == {"already_there": 1_000, "files": 300}


def test_a_rebuilt_buffer_keeps_it_and_no_text_is_held(log):
    (read,) = log.reply("m1", 1_000, 0, "Read")
    log.result(read, "secret-text " * 50)
    log.reply("m2", 1_300)
    log.made_of()
    assert "secret" not in str(log.state)
    capture = context_window.stamp({}, "claude_code", {"context": log.state["context"]}, None)
    assert context_window.stamp(context_window.restored(capture), "claude_code", None, None) == capture


@pytest.mark.parametrize("made_of", [{"files": 10}, {"already_there": 5, "files": 4}, {"already_there": 10, "files": -1, "web": 1}, "x"])
def test_parts_that_do_not_add_up_are_dropped(made_of):
    block = {"version": 1, "tokens": 10, "start_tokens": 5, "peak_tokens": 10, "requests": 2, "source": "claude_transcript", "made_of": made_of}
    read = context_window_block({"capture": {"context_window": block}})
    assert read is not None and read["tokens"] == 10 and "made_of" not in read


def test_an_app_that_predates_it_still_takes_how_full_it_was():
    receipt = {"context_window": {"version": 1, "tokens": 10, "made_of": {"already_there": 10}}}
    without_rejected(receipt, "context_window")
    assert receipt == {"context_window": {"version": 1, "tokens": 10}}
    without_rejected(receipt, "context_window")
    assert receipt == {}
