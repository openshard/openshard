"""A cache-write total can be recovered only from both recorded durations."""

import json

import pytest

from openshard.adapters.claude_transcript_usage import read_transcript_usage


def _read(tmp_path, **fields):
    path = tmp_path / "session.jsonl"
    usage = {"input_tokens": 7, "output_tokens": 13, "cache_read_input_tokens": 0, **fields}
    message = {"id": "msg_1", "model": "claude-sonnet-4-5", "usage": usage}
    line = json.dumps({"type": "assistant", "message": message}) + "\n"
    path.write_text(line * 2, encoding="utf-8")
    return read_transcript_usage(path)


def test_record_both_cache_durations_once(tmp_path):
    split = {"ephemeral_5m_input_tokens": 10, "ephemeral_1h_input_tokens": 23}
    result = _read(tmp_path, cache_creation=split)
    assert result and result["complete"]
    assert result["messages"] == 1
    assert result["totals"]["cache_creation"] == 33
    assert result["totals"]["cache_creation_unsplit"] == 0
    assert result == _read(tmp_path, cache_creation=split, cache_creation_input_tokens=33)


@pytest.mark.parametrize("value", [None, True, -1, 1.5, "3"])
def test_invalid_cache_duration_cannot_replace_a_missing_total(tmp_path, value):
    assert _read(tmp_path, cache_creation={"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": value}) is None


def test_never_replace_an_explicit_invalid_total_or_assume_a_missing_duration(tmp_path):
    split = {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0}
    assert _read(tmp_path, cache_creation=split, cache_creation_input_tokens=None) is None
    assert _read(tmp_path, cache_creation={"ephemeral_5m_input_tokens": 10}) is None
    assert _read(tmp_path, cache_creation={**split, "future_duration": 9}) is None
    assert _read(tmp_path, cache_creation=split)["totals"]["cache_creation"] == 0
