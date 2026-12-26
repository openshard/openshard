"""Search reads its fields from the record, without building a Receipt, and they are the Receipt's own."""

from __future__ import annotations

import json
import random

import pytest

from openshard.history import query
from openshard.history.brief_records import BriefRecords, whole_record
from openshard.history.search_fields import search_fields
from openshard.history.shard_contract import build_shard_receipt
from openshard.history.task_identity import new_task_id

CHECK_EVENT = {"event_type": "check.completed", "status": "failed", "action": "pytest", "source": "claude_code_hooks",
               "occurred_at": "2026-10-18T10:00:00Z", "metadata": {"command": "pytest", "kind": "test", "tool": "Bash"}}


def _block(status: str) -> dict:
    return {"schema_version": 1, "status": status, "source": "agent", "observation_mode": "hook",
            "checks": [{"name": "pytest", "status": s, "kind": "test"} for s in ("passed", status)]}


CHOICES: dict[str, list] = {
    "task": ["Fix the Login Flow", "", None, "A long task " * 12, "\u00c9t\u00e9 " * 30],
    "executor": ["claude_code", "claude_code_hooks", "codex", "native", "osn_loop", "opencode", "direct", "new", None],
    "workflow": ["native", "opencode", "other", None], "adapter": ["opencode", None],
    "import_source": ["claude_code", "codex", None], "retry_triggered": [True, False],
    "capture": [{"agent": "codex"}, {"agent": "new"}, {"agent": "claude_code", "hook_events_dropped": 2}, {}, None],
    "task_id": [new_task_id(), "bad", 7, None], "receipt_id": ["rcpt_" + "a" * 32, "bad", None],
    "verification": [_block(s) for s in ("passed", "failed", "partial", "unknown", "skipped", "not_run")]
                    + [None, {}, "bad", {"status": "passed"}],
    "verification_attempted": [True, False, None], "verification_passed": [True, False, None],
    "final_report": [{"verification_attempted": True, "verification_passed": False}, {}, None],
    "review_checks": [[{"status": "passed"}, {"status": "failed"}, {"status": "skipped"}], [], None],
    "osn_verification_contract": [{"enabled": True, "status": s} for s in ("passed", "failed", "manual_review", "skipped")]
                                 + [{"enabled": False}, None],
    "events": [[CHECK_EVENT], [], None, "bad"],
}


def _random_record(rng: random.Random) -> dict:
    record = {"schema_version": "1.2", "timestamp": "2026-10-18T10:00:00Z", "shard_id": "Shard-20261018-0001"}
    for name in rng.sample(sorted(CHOICES), rng.randrange(len(CHOICES))):
        record[name] = rng.choice(CHOICES[name])
    return record


def _of_receipt(record: dict) -> dict[str, str]:
    receipt = build_shard_receipt(record, index=0)
    return {name: (getattr(receipt, name) or "").lower() for name in query.SEARCH_FIELDS}


def test_the_fields_are_those_of_the_receipt_for_random_records(tmp_path) -> None:
    rng, runs, statuses = random.Random(17), tmp_path / "runs.jsonl", set()
    runs.write_text("".join(json.dumps(_random_record(rng)) + "\n" for _ in range(4000)), encoding="utf-8")
    briefs = BriefRecords().load(runs)
    assert len(briefs) == 4000
    for brief in briefs:
        whole = whole_record(brief)
        expected = _of_receipt(whole)
        assert search_fields(brief, "Shard-20261018-0001") == expected
        assert search_fields(whole, "Shard-20261018-0001") == expected
        statuses.add(expected["status"])
    assert len(statuses) >= 7


@pytest.mark.parametrize("cached", [True, False])
def test_a_search_builds_only_the_receipts_it_returns(tmp_path, monkeypatch, cached) -> None:
    runs = tmp_path / ".openshard" / "runs.jsonl"
    runs.parent.mkdir()
    runs.write_text("".join(json.dumps({
        "shard_id": f"shard-20261018-{i:04d}", "timestamp": f"2026-10-18T10:00:{i:02d}Z",
        "task": "login flow" if i % 2 else "cache key", "verification": _block("failed"),
    }) + "\n" for i in range(40)), encoding="utf-8")
    built = []
    real = query.build_shard_receipt
    monkeypatch.setattr(query, "build_shard_receipt", lambda *a, **k: built.append(1) or real(*a, **k))
    hits = query.search_history("LOGIN failed", limit=3, repo_path=tmp_path, cache=query.HistoryCache() if cached else None)
    assert [h.shard.shard_id for h in hits] == [f"shard-20261018-00{i}" for i in (39, 37, 35)]
    assert len(built) == 3
