"""The MCP server keeps a brief of each record and opens only the ones it shows, with the same answers."""

from __future__ import annotations

import json
import os
import random
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from openshard.history import query as q
from openshard.history.brief_records import BRIEF_FIELDS, BriefRecord, BriefRecords, whole_record
from openshard.history.shard_hash import compute_shard_hash
from openshard.history.store import coerced_record, load_history
from openshard.verification.post_session import ATTESTATIONS_FILENAME, KIND_POST_SESSION

TASK_ID = "task_01890a5d-ac96-774b-bcce-b302099a8057"
RECEIPT_IDS = [f"rcpt_01890a5d-ac96-774b-bcce-b302099a805{n}" for n in range(6)]
PATHS = ["src/cache/store.py", "src/parser/lexer.py", "frontend/utils.py", "backend\\utils.py", "docs/guide.md"]
QUERIES = ["fix the cache", "speed up src/cache/store.py", "utils.py lexer", "codex parser", "s1", "é cache", ""]


def _runs(root: Path) -> Path:
    return root / ".openshard" / "runs.jsonl"


def _write(root: Path, lines: list[str], age: float = 60.0) -> None:
    path = _runs(root)
    path.parent.mkdir(exist_ok=True)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    then = time.time() - age
    os.utime(path, (then, then))


def _entry(rng: random.Random) -> dict:
    ts = f"2026-08-{rng.randint(1, 28):02d}T10:00:0{rng.randint(0, 9)}Z"
    entry: dict = {"timestamp": ts, "task": rng.choice(["fix the cache", "parser speed", "write docs", "Ré cache 🚀", ""])}
    optional = {
        "run_id": lambda: ts, "shard_id": lambda: f"s{rng.randint(1, 5)}", "attempt_number": lambda: rng.randint(1, 4),
        "receipt_id": lambda: rng.choice(RECEIPT_IDS), "task_id": lambda: rng.choice([TASK_ID, "nope"]),
        "repo_identity": lambda: rng.choice(["github.com/acme/alpha", "github.com/acme/beta"]),
        "repo_name": lambda: rng.choice(["alpha", "beta"]), "workspace_path": lambda: "C:\\work\\alpha",
        "executor": lambda: rng.choice(["native", "claude_hooks", "codex_hooks", "someone_else"]),
        "workflow": lambda: rng.choice(["native", "opencode", "hooks"]), "adapter": lambda: "opencode",
        "retry_triggered": lambda: rng.random() < 0.5, "import_source": lambda: "codex",
        "capture": lambda: {"agent": rng.choice(["codex", "cursor", "x"]), "transcript": "secret", "task_status": "turn_completed"},
        "files_detail": lambda: [{"path": p, "change_type": "update", "raw_diff": "secret"} for p in rng.sample(PATHS, 2)],
        "diff_review": lambda: {"changed_files": rng.sample(PATHS, 2), "added_lines": 3},
        "final_report": lambda: {"diff_files": rng.sample(PATHS, 1), "summary": "x", "findings": [
            {"severity": rng.choice(["High", "Note"]), "path": rng.choice(PATHS), "message": "look"}]},
        "findings": lambda: [{"severity": rng.choice(["High", "Note", None]), "path": rng.choice(PATHS), "message": "m"}, "odd"],
        "verification_attempted": lambda: True, "verification_passed": lambda: rng.choice([True, False, None]),
        "osn_verification_contract": lambda: {"status": rng.choice(["passed", "failed"]), "reason": "r"},
        "review_checks": lambda: [{"name": "c", "status": rng.choice(["passed", "failed"])}],
        "metadata": lambda: {"token": "abc", "k": 1}, "raw_prompt": lambda: "secret", "summary": lambda: "done",
        "schema_version": lambda: "1.2", "events": lambda: [{"event_type": "session.started"}],
        "_integrity_as_stored": lambda: "valid",
    }
    for name, make in optional.items():
        if rng.random() < 0.45:
            entry[name] = make()
    if rng.random() < 0.4:
        entry["content_hash"] = compute_shard_hash(entry) if rng.random() < 0.7 else "sha256:edited"
    return entry


def _line(rng: random.Random) -> str:
    if rng.random() < 0.1:
        return rng.choice(["", "  ", "{broken", "42", "null", "[]", "{}"])
    return json.dumps(_entry(rng), ensure_ascii=rng.random() < 0.5)


def _outcome(ask):
    try:
        return repr(ask())
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"


def _answers(root: Path, cache: q.HistoryCache | None) -> list[str]:
    at = {"repo_path": root, "cache": cache}
    asks = [lambda: q.list_shards(**at), lambda: q.list_shards(limit=2, repo="alpha", **at),
            lambda: q.list_receipts_by_task(TASK_ID, **at)]
    asks += [lambda t=t, r=r: q.relevant_context(t, repo=r, **at) for t in QUERIES for r in (None, "acme/alpha")]
    asks += [lambda t=t: q.search_history(t, limit=3, **at) for t in ("cache", "passed", "codex", "rcpt_")]
    asks += [lambda i=i: q.get_receipt(i, **at) for i in ("s1", "s2", *RECEIPT_IDS)]
    asks += [lambda i=i: q.get_shard(i, **at) for i in ("s3", "nope")]
    asks += [lambda: q.get_receipt(run_id="2026-08-05T10:00:05Z", **at)]
    return [_outcome(ask) for ask in asks]


@pytest.mark.parametrize("seed", range(8))
def test_every_answer_matches_a_whole_read_through_random_changes(tmp_path, seed):
    rng = random.Random(seed)
    lines = [_line(rng) for _ in range(12)]
    evidence: list[dict] = []
    cache = q.HistoryCache()
    for _ in range(6):
        for _ in range(rng.randint(0, 3)):
            action = rng.random()
            if action < 0.5 or not lines:
                lines.append(_line(rng))
            elif action < 0.7:
                lines[rng.randrange(len(lines))] = _line(rng)
            elif action < 0.8:
                lines.append(rng.choice(lines))
            else:
                del lines[rng.randrange(len(lines))]
        _write(tmp_path, lines, age=rng.choice([0.0, 60.0]))
        if rng.random() < 0.5:
            evidence.append({"kind": KIND_POST_SESSION, "receipt_id": rng.choice(RECEIPT_IDS),
                             "status": rng.choice(["passed", "failed"]), "recorded_at": "2026-08-30T10:00:00Z"})
            (tmp_path / ".openshard" / ATTESTATIONS_FILENAME).write_text(
                "".join(json.dumps(e) + "\n" for e in evidence), encoding="utf-8")
        assert _answers(tmp_path, cache) == _answers(tmp_path, None)


def test_a_brief_opens_as_the_record_the_history_loader_returns(tmp_path):
    rng = random.Random(1)
    _write(tmp_path, [_line(rng) for _ in range(200)])
    briefs = BriefRecords().load(_runs(tmp_path))
    whole = load_history(_runs(tmp_path))
    assert [json.dumps(whole_record(b)) for b in briefs] == [json.dumps(r) for r in whole]
    assert all(set(b) <= BRIEF_FIELDS for b in briefs)
    assert "secret" not in json.dumps(briefs)


def test_no_reader_uses_a_field_the_brief_does_not_hold(tmp_path, monkeypatch):
    """A field read from a brief that it never holds would silently change an answer."""
    asked: set[str] = set()

    def note(self, key, *default):
        asked.add(key)
        return dict.get(self, key, *default)

    def contains(self, key):
        asked.add(key)
        return dict.__contains__(self, key)

    monkeypatch.setattr(BriefRecord, "get", note, raising=False)
    monkeypatch.setattr(BriefRecord, "__contains__", contains, raising=False)
    monkeypatch.setattr(BriefRecord, "__getitem__", note, raising=False)
    rng = random.Random(2)
    _write(tmp_path, [_line(rng) for _ in range(150)])
    _answers(tmp_path, q.HistoryCache())
    assert {"task", "files_detail", "review_checks", "capture"} <= asked
    assert asked <= BRIEF_FIELDS


def test_only_the_records_shown_are_opened(tmp_path):
    _write(tmp_path, [json.dumps({"timestamp": f"2026-08-01T10:00:{n:02d}Z", "shard_id": f"s{n}", "task": "cache work"})
                      for n in range(40)])
    cache = q.HistoryCache()
    with patch("openshard.history.brief_records.coerced_record",
               wraps=coerced_record) as opened:
        assert len(q.relevant_context("cache", limit=3, repo_path=tmp_path, cache=cache).matches) == 3
        assert opened.call_count == 3
        assert len(q.list_shards(limit=2, repo_path=tmp_path, cache=cache)) == 2
        assert opened.call_count == 5


def test_later_evidence_opens_no_receipt_for_a_search_that_returns_none(tmp_path):
    _write(tmp_path, [json.dumps({"timestamp": f"2026-08-01T10:00:0{n}Z", "receipt_id": RECEIPT_IDS[n], "shard_id": f"s{n}",
                                  "task": "cache work"}) for n in range(6)])
    cache = q.HistoryCache()
    q.search_history("cache", repo_path=tmp_path, cache=cache)
    (tmp_path / ".openshard" / ATTESTATIONS_FILENAME).write_text(json.dumps(
        {"kind": KIND_POST_SESSION, "receipt_id": RECEIPT_IDS[2], "status": "failed"}) + "\n", encoding="utf-8")
    with patch.object(q, "build_shard_receipt", wraps=q.build_shard_receipt) as build:
        q.search_history("nothing matches this", repo_path=tmp_path, cache=cache)
    assert not build.call_args_list
    hits = q.search_history("cache", repo_path=tmp_path, cache=cache)
    assert hits == q.search_history("cache", repo_path=tmp_path)  # what is returned carries the new evidence
