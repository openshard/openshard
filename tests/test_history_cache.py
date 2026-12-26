"""``HistoryCache``: the MCP server's parsed history gives the same answers as a fresh read, only sooner."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from openshard.history import brief_records
from openshard.history import query as q
from openshard.history.brief_records import BriefRecords
from openshard.history.jsonl_store import append_jsonl, write_jsonl

TASK_ID = "task_01890a5d-ac96-774b-bcce-b302099a8057"


def _entry(n: int, task: str, **extra) -> dict:
    ts = f"2026-08-{n:02d}T10:00:00Z"
    return {
        "schema_version": "1.2", "timestamp": ts, "run_id": ts, "task": task, "workflow": "native",
        "executor": "native", "retry_triggered": False, "verification_attempted": True,
        "verification_passed": True, "summary": "done", "repo_name": "alpha", **extra,
    }


def _runs(root: Path) -> Path:
    return root / ".openshard" / "runs.jsonl"


def _settle(root: Path, age: float = 60.0) -> None:
    """Make the history files look untouched for *age* seconds, so the cache may trust them."""
    then = time.time() - age
    for path in (root / ".openshard").glob("*.jsonl"):
        os.utime(path, (then, then))


def _answers(root: Path, cache: q.HistoryCache | None) -> list:
    shards = q.list_shards(repo_path=root, cache=cache)
    return [
        shards,
        q.search_history("cache", repo_path=root, cache=cache),
        q.search_history("cache", repo="alpha", repo_path=root, cache=cache),
        q.relevant_context("fix the cache", repo_path=root, cache=cache),
        q.list_receipts_by_task(TASK_ID, repo_path=root, cache=cache),
        [q.get_shard(s.shard_id, repo_path=root, cache=cache) for s in shards],
        [q.get_receipt(s.shard_id, repo_path=root, cache=cache) for s in shards],
    ]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    write_jsonl(_runs(tmp_path), [
        _entry(1, "fix the cache", shard_id="s1", verification_passed=False),
        _entry(2, "fix the cache again", shard_id="s1", attempt_number=2, task_id=TASK_ID),
        _entry(3, "write docs", shard_id="s2", repo_name="beta"),
    ])
    _settle(tmp_path)
    return tmp_path


def test_same_answers_as_a_fresh_read_and_entries_are_never_mutated(root):
    cache = q.HistoryCache()
    expected = _answers(root, None)
    assert expected[4], "the fixture must exercise the task lookup"
    assert _answers(root, cache) == expected
    held = copy.deepcopy(cache._records._by_line)
    assert _answers(root, cache) == expected
    assert cache._records._by_line == held


def test_unchanged_history_is_read_once(root):
    cache = q.HistoryCache()
    with patch.object(BriefRecords, "load", autospec=True, side_effect=BriefRecords.load) as spy:
        for _ in range(3):
            _answers(root, cache)
    assert spy.call_count == 1


def test_a_record_written_moments_ago_is_not_trusted_by_timestamp(root):
    """Same size, same inode, same mtime: only re-reading a fresh file can notice this edit."""
    cache = q.HistoryCache()
    path = _runs(root)
    _settle(root, age=0.0)
    before = path.stat()
    assert q.search_history("docs", repo_path=root, cache=cache)
    with path.open("r+b") as fh:
        data = fh.read().replace(b"write docs", b"write code")
        fh.seek(0)
        fh.write(data)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (before.st_ino, before.st_size, before.st_mtime_ns)
    assert not q.search_history("docs", repo_path=root, cache=cache)
    assert q.search_history("code", repo_path=root, cache=cache)


def test_changes_on_disk_are_seen_and_only_changed_lines_are_parsed(root):
    cache = q.HistoryCache()
    _answers(root, cache)
    append_jsonl(_runs(root), _entry(4, "cache the parser", shard_id="s3"))
    with patch.object(brief_records, "_brief", wraps=brief_records._brief) as spy:
        answers = _answers(root, cache)
    assert [call.args[1] for call in spy.call_args_list] == _runs(root).read_bytes().splitlines()[-1:]
    assert answers == _answers(root, None)
    assert len(answers[0]) == 3

    _runs(root).unlink()
    assert q.list_shards(repo_path=root, cache=cache) == []


def test_a_tampered_line_still_reads_as_a_mismatch(root):
    from openshard.history.shard_hash import compute_shard_hash

    good = _entry(5, "sealed work", shard_id="s5")
    good["content_hash"] = compute_shard_hash(good)
    append_jsonl(_runs(root), good)
    cache = q.HistoryCache()
    assert q.get_receipt("s5", repo_path=root, cache=cache) == q.get_receipt("s5", repo_path=root)
    text = _runs(root).read_text(encoding="utf-8").replace("sealed work", "edited work")
    _runs(root).write_text(text, encoding="utf-8")
    seen = q.get_receipt("s5", repo_path=root, cache=cache)
    assert seen == q.get_receipt("s5", repo_path=root)
    assert seen.integrity_status == "mismatch"


def test_later_verification_evidence_changes_search_answers(root):
    from openshard.verification.post_session import KIND_POST_SESSION

    cache = q.HistoryCache()
    _answers(root, cache)
    run_id = q.get_receipt("s2", repo_path=root).run_id
    append_jsonl(root / ".openshard" / "verifications.jsonl", {
        "kind": KIND_POST_SESSION, "run_id": run_id, "status": "failed", "recorded_at": "2026-08-05T10:00:00Z",
    })
    assert _answers(root, cache) == _answers(root, None)


def test_one_cache_can_follow_a_change_of_checkout(root, tmp_path_factory):
    other = tmp_path_factory.mktemp("other")
    write_jsonl(_runs(other), [_entry(1, "cache elsewhere", shard_id="o1")])
    cache = q.HistoryCache()
    assert _answers(root, cache) == _answers(root, None)
    assert _answers(other, cache) == _answers(other, None)
    assert _answers(root, cache) == _answers(root, None)


def test_mcp_server_sees_a_receipt_written_between_two_calls(root):
    pytest.importorskip("mcp")
    from openshard.mcp.server import build_server

    server = build_server(repo_path=root)

    def shards() -> list[str]:
        result = asyncio.run(server.call_tool("recent_shards", {}))
        return [json.loads(block.text)["shard_id"] for block in result.content]

    assert shards() == ["s2", "s1"]
    append_jsonl(_runs(root), _entry(6, "new work", shard_id="s6"))
    assert shards() == ["s6", "s2", "s1"]


def test_search_builds_receipts_only_for_what_it_returns(root):
    write_jsonl(_runs(root), [_entry(n, f"fix the cache {'twice cache' if n == 4 else ''}", shard_id=f"s{n}")
                              for n in range(1, 13)])
    _settle(root)
    cache = q.HistoryCache()
    everything = q.search_history("cache", limit=100, repo_path=root, cache=cache)
    assert len(everything) == 12
    with patch.object(q, "build_shard_receipt", wraps=q.build_shard_receipt) as build:
        assert q.search_history("cache", limit=3, repo_path=root, cache=cache) == everything[:3]
    assert build.call_count == 3
    with patch.object(q, "build_shard_receipt", wraps=q.build_shard_receipt) as build:
        assert q.search_history("cache", limit=3, repo_path=root) == everything[:3]
    assert build.call_count == 3


def test_search_fails_only_when_a_receipt_it_returns_cannot_be_built(root):
    """One record no reader can build does not stop a search that would not return it."""
    def build(entry, **kwargs):
        if entry["shard_id"] == "s1":
            raise TypeError("cannot build")
        return build_real(entry, **kwargs)

    build_real = q.build_shard_receipt
    cache = q.HistoryCache()
    with patch.object(q, "build_shard_receipt", build):
        for use in (None, cache, cache):
            newest = q.search_history("docs", limit=1, repo_path=root, cache=use)
            assert newest and newest[0].shard.shard_id != "s1"
            with pytest.raises(TypeError, match="cannot build"):
                q.search_history("cache", limit=100, repo_path=root, cache=use)
