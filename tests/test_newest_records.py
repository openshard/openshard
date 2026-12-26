"""Commands that use the newest few records parse only those, and answer as if they had parsed all."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.cli import main as cli_main
from openshard.cli import stats_cmd
from openshard.cli.ui import home
from openshard.history import store
from openshard.history.shard_hash import INTEGRITY_AS_STORED_FIELD

COUNT = 80


def _record(n: int, **extra) -> dict:
    return {
        "schema_version": "1.2", "timestamp": f"2026-10-01T{n // 60:02d}:{n % 60:02d}:00Z", "run_id": f"run-{n}",
        "shard_id": f"shard_{n:04d}", "receipt_id": f"rcpt_{n:04d}", "task": f"task {n}", "workflow": "native",
        "executor": "native", "execution_model": "m/one", "estimated_cost": n / 100, "duration_seconds": n,
        "verification_attempted": n % 2 == 0, "verification_passed": n % 3 == 0, **extra,
    }


def _write(repo: Path, lines: list[str], ending: str = "\n") -> Path:
    path = repo / ".openshard" / "runs.jsonl"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(("\n".join(lines) + ending).encode("utf-8"))
    return path


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _random_line(rng: random.Random, n: int) -> str:
    kind = rng.randrange(9)
    if kind == 0:
        return rng.choice(["", "   ", "{torn", "[1]", "null", '"text"', "\r"])
    record = _record(n)
    if kind == 1:
        del record["shard_id"]
    if kind == 2:
        record[INTEGRITY_AS_STORED_FIELD] = "valid"
    if kind == 3:  # splitlines ends a line at U+2028 even inside a JSON string
        return json.dumps({**record, "task": "one\u2028two"}, ensure_ascii=False)
    if kind == 4:
        return json.dumps(record) + "\u2028" + json.dumps(_record(n + 500))
    return json.dumps(record) + rng.choice(["", "", "\r", "  "])


def test_the_newest_records_are_the_end_of_the_whole_history(repo):
    rng = random.Random(13)
    for _ in range(400):
        lines = [_random_line(rng, n) for n in range(rng.randrange(12))]
        path = _write(repo, lines, rng.choice(["\n", "", "\n\n", "\r\n"]))
        whole = store.load_history(path, coerce=False)
        limit = rng.randrange(1, 9)
        assert store.newest_records(path, limit) == whole[-limit:]
        numbered = store.newest_numbered_records(path, limit)
        assert [record for _, record in numbered] == whole[-limit:]
        first = len(whole) - len(numbered)
        for at, (index, record) in enumerate(numbered, first):
            assert index == (None if record.get("shard_id") else at)


def test_a_missing_history_has_no_newest_records(repo):
    assert store.newest_records(repo / "none.jsonl", 3) == []
    assert store.newest_numbered_records(repo / "none.jsonl", 3) == []


COMMANDS = [
    (["stats", "completeness", "--json"], 20),
    (["stats", "completeness", "--limit", "3"], 3),
    (["stats", "failures", "--json"], 20),
    (["stats", "failures", "--limit", "100"], COUNT),
    (["stats", "routing", "--limit", "5", "--json"], 5),
    (["export-runs", "--limit", "4"], 4),
    (["export-runs", "--limit", "4", "--preview"], 4),
    (["usage", "coverage", "--json"], 50),
    ([], 3),
]


@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize(("args", "used"), COMMANDS)
def test_only_the_records_used_are_parsed_and_the_answer_is_the_same(repo, monkeypatch, args, used, named):
    monkeypatch.setattr("openshard.cli.ui.onboarding._should_run_onboarding", lambda: False)
    records = [_record(n) for n in range(COUNT)]
    if not named:
        for record in records:
            del record["shard_id"]
    _write(repo, [json.dumps(record) for record in records])
    parsed: list[str] = []
    parse = store._parse_record
    with monkeypatch.context() as patch:
        patch.setattr(store, "_parse_record", lambda line: (parsed.append(line), parse(line))[1])
        quick = CliRunner().invoke(cli_main.cli, args)
    assert quick.exit_code == 0, quick.output
    if named:
        assert len(parsed) == used

    def the_end_of_all(path, limit, *, number=True):
        whole = store.load_history(path, coerce=False)
        return list(enumerate(whole))[-limit:]

    monkeypatch.setattr(store, "newest_numbered_records", the_end_of_all)
    monkeypatch.setattr(stats_cmd, "_newest_runs", the_end_of_all)
    assert CliRunner().invoke(cli_main.cli, args).output == quick.output


def test_home_shows_no_receipts_when_the_history_does_not_decode(repo):
    path = _write(repo, [json.dumps(_record(1))])
    path.write_bytes(b"\xff\n" + path.read_bytes())
    assert home._recent_receipts(path) == []
