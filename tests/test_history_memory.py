"""A long-lived reader holds each stored line once: as its record, with repeated text shared.

``load_history``'s *reuse* used to be keyed by the lines themselves, so the
MCP server and the sync timer held the whole history file next to its records.
"""

from __future__ import annotations

import json
import tracemalloc
from pathlib import Path

from openshard.history.store import PassRecords, load_history

DETAIL = "Changed because the request asked for it. " * 20


def _history(tmp_path: Path, records: list) -> Path:
    path = tmp_path / ".openshard" / "runs.jsonl"
    path.parent.mkdir(exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def _record(n: int) -> dict:
    return {
        "timestamp": "2026-10-01T10:00:00Z", "task": f"Tâche {n} 🚀", "attempt_number": 1,
        "files_detail": [{"path": f"pkg/mod{i}.py", "change_type": "update", "summary": DETAIL + str(i)}
                         for i in range(10)],
        "usage": {"cost": 0.0, "known": True, "missing": None, "tokens": 1},
    }


def test_records_are_the_same_with_and_without_reuse(tmp_path):
    path = _history(tmp_path, [_record(1), _record(2), "not an object", _record(1), {"task": "x", "content_hash": "bad"}])
    plain = load_history(path)
    for reuse in ({}, PassRecords()):
        first = load_history(path, reuse=reuse)
        again = load_history(path, reuse=reuse)
        # Compared as text: 1, 1.0 and True are equal in Python but not in a Receipt.
        assert json.dumps(first) == json.dumps(again) == json.dumps(plain)


def test_a_changed_line_is_read_again_and_a_removed_one_is_let_go(tmp_path):
    reuse: dict = {}
    first = load_history(_history(tmp_path, [_record(1), _record(2)]), reuse=reuse)
    second = load_history(_history(tmp_path, [_record(3), _record(2)]), reuse=reuse)
    assert second[0]["task"] == _record(3)["task"]
    assert second[1] is first[1]
    assert len(reuse) == 2


def test_repeated_text_is_held_once(tmp_path):
    reuse: dict = {}
    path = _history(tmp_path, [_record(n) for n in range(200)])
    load_history(path)  # imports and caches are not what is measured
    tracemalloc.start()
    try:
        records = load_history(path, reuse=reuse)
        held, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(records) == 200
    assert held < path.stat().st_size


def test_a_deeply_nested_record_is_still_read(tmp_path):
    deep: dict = {}
    for _ in range(400):
        deep = {"in": [deep]}
    path = _history(tmp_path, [{"task": "deep", "extra": deep}])
    assert load_history(path, reuse={}) == load_history(path)
