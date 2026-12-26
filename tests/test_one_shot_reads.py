"""Commands that show a few records open only those, and answer as if they had opened all."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.cli import main as cli_main
from openshard.history import query as q
from openshard.history.jsonl_store import append_jsonl
from openshard.history.receipt_identity import new_receipt_id
from openshard.history.shard_hash import compute_shard_hash
from openshard.history.task_identity import new_task_id

TASK_ID = new_task_id()
COUNT = 30


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    history = tmp_path / ".openshard"
    history.mkdir()
    for n in range(COUNT):
        entry = {
            "schema_version": "1.2", "timestamp": f"2026-10-01T10:{n:02d}:00Z", "run_id": f"run-{n}",
            "task": f"{'repair the lexer' if n % 10 == 3 else 'tidy docs'} {n}", "workflow": "import",
            "receipt_id": new_receipt_id(), "shard_id": f"shard_{n - n % 2:04d}", "repo_name": "alpha",
            "files_detail": [{"path": f"src/file{n}.py", "change_type": "update"}],
            "verification_attempted": True, "verification_passed": n % 3 != 0, "raw_prompt": "never shown",
        }
        if n in (4, 5, 20):
            entry["task_id"] = TASK_ID
        entry["content_hash"] = compute_shard_hash(entry)
        if n == 13:
            entry["task"] += " edited"  # its integrity must still read as a mismatch
        append_jsonl(history / "runs.jsonl", entry)
    with (history / "runs.jsonl").open("a", encoding="utf-8") as fh:
        fh.write("{torn\n[1]\n\n")
    return tmp_path


COMMANDS = [
    (["context", "repair the lexer", "--limit", "2"], 4),
    (["context", "src/file13.py", "--json"], 4),
    (["context", "--json"], 0),
    (["context", "lexer", "--repo", "elsewhere", "--json"], 0),
    (["task", "attempts", TASK_ID, "--json"], 3),
    (["task", "attempts", new_task_id()], 0),
    (["stats", "--limit", "3", "--json"], 6),
    (["stats", "--limit", "3"], 6),
]


@pytest.mark.parametrize(("args", "opened_at_most"), COMMANDS)
def test_only_the_records_shown_are_opened_and_the_answer_is_the_same(repo, monkeypatch, args, opened_at_most):
    opened: list[str] = []
    whole = q.whole_record

    def counting(entry):
        opened.append(entry.get("run_id"))
        return whole(entry)

    with monkeypatch.context() as patch:
        patch.setattr(q, "whole_record", counting)
        quick = CliRunner().invoke(cli_main.cli, args)
    assert quick.exit_code == 0, quick.output
    assert len(set(opened)) <= opened_at_most

    load_groups = q._load_groups
    monkeypatch.setattr(q, "_load_groups", lambda path, name, cache=None: load_groups(path, name))
    full = CliRunner().invoke(cli_main.cli, args)
    assert quick.output == full.output
    if "--json" in args:
        json.loads(quick.output)


def test_stats_without_a_limit_reads_the_whole_history_once(repo, monkeypatch):
    caches: list[object] = []
    load_groups = q._load_groups
    monkeypatch.setattr(q, "_load_groups",
                        lambda path, name, cache=None: (caches.append(cache), load_groups(path, name, cache))[1])
    result = CliRunner().invoke(cli_main.cli, ["stats", "--json"])
    assert result.exit_code == 0, result.output
    assert caches == [None]
