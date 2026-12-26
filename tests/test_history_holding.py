"""Commands about one task or Shard parse only the lines of ``runs.jsonl`` that hold its id.

``history.store.history_holding`` must give a reader that picks records by a
stored id the same records a whole ``load_history`` gives it, for any file.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.history import run_attempt, store
from openshard.history.shard_hash import compute_shard_hash
from openshard.history.store import history_holding, load_history
from openshard.history.task_identity import new_task_id
from openshard.learning.signals import last_entry_by, read_entries

TASK, OTHER_TASK = new_task_id(), new_task_id()
SHARD = "shard-20261018-0001"
FIELDS = ("task_id", "shard_id", "receipt_id")


def _rec(task: object = OTHER_TASK, **extra) -> dict:
    entry = {"schema_version": "1.2", "timestamp": "2026-10-18T10:00:00Z", "task": "t", "executor": "native",
             "task_id": task, "shard_id": "shard-20261018-0009", "receipt_id": "rcpt_" + "a" * 32, **extra}
    entry["content_hash"] = compute_shard_hash(entry)
    return entry


def _escaped(text: str, value: str) -> str:
    """*text* with *value* spelled in JSON escapes, as another program could write it."""
    return text.replace(value, "".join(f"\\u{ord(c):04x}" for c in value))


HIT = json.dumps(_rec(TASK, shard_id=SHARD))
MISS = json.dumps(_rec())
OSN = json.dumps(_rec(TASK, executor="osn_loop"))
PIECES = [
    HIT, HIT, MISS, MISS, OSN, HIT[:60], HIT[50:], "junk", "", "  ", "[1]", "{}", "null", "\ufeff",
    json.dumps(_rec(TASK, shard_id=None)), json.dumps(_rec(TASK, shard_id="")), json.dumps(_rec(7)),
    json.dumps(_rec(task=TASK)), json.dumps(_rec(note={"task_id": TASK})), json.dumps(_rec(shard_id=TASK)),
    json.dumps(_rec(TASK, _integrity_as_stored="valid", raw_output="secret")),
    json.dumps(_rec(TASK, x="Q")).replace("Q", "a\u2028b"), _escaped(HIT, TASK), _escaped(HIT, "task_id"),
    _escaped(OSN, "osn_loop"), json.dumps(_rec(note="osn_loop")), HIT.replace("native", "changed"),
    HIT[:-1] + f', "task_id": "{OTHER_TASK}"}}', MISS[:-1] + f', "task_id": "{TASK}"}}',
]
SEPARATORS = ["\n"] * 6 + ["\r\n", "\r", "\x0b", "\x1c", "\x85", "\u2028", " "]
KEYS = [TASK, OTHER_TASK, SHARD, "task_unknown", "a", "", "caf\u00e9", 'x"y']


def _write(tmp_path: Path, content: str) -> Path:
    runs = tmp_path / ".openshard" / "runs.jsonl"
    runs.parent.mkdir(parents=True, exist_ok=True)
    runs.write_bytes(content.encode("utf-8"))
    return runs


def _random_history(rng: random.Random) -> str:
    return "".join(rng.choice(PIECES) + rng.choice(SEPARATORS) for _ in range(rng.randrange(8)))


@pytest.mark.parametrize("coerce", [True, False])
def test_it_holds_what_a_whole_load_holds_on_random_histories(tmp_path, coerce) -> None:
    rng, found = random.Random(29), 0
    for _ in range(400):
        runs = _write(tmp_path, _random_history(rng))
        whole = load_history(runs, coerce=coerce)
        for key in KEYS:
            got = history_holding(runs, key, coerce=coerce)
            for field in FIELDS:
                expected = [e for e in whole if e.get(field) == key]
                assert [e for e in got if e.get(field) == key] == expected
                found += len(expected)
            if any(e.get("task_id") == key and not e.get("shard_id") for e in whole):
                assert got == whole  # such a record is named by its position
    assert found > 200


def test_the_last_entry_by_an_executor_is_the_one_a_whole_read_finds(tmp_path) -> None:
    rng, found = random.Random(31), 0
    for _ in range(400):
        runs = _write(tmp_path, _random_history(rng))
        expected = next((e for e in reversed(read_entries(runs)[0]) if e.get("executor") == "osn_loop"), None)
        assert last_entry_by(runs, executor="osn_loop") == expected
        found += expected is not None
    assert found > 20


def test_a_missing_history_is_empty(tmp_path) -> None:
    assert history_holding(tmp_path / "runs.jsonl", TASK) == []
    assert last_entry_by(tmp_path / "runs.jsonl", executor="osn_loop") is None


@pytest.mark.parametrize("command", [
    ["workflow", "timeline", "--task-id", TASK, "--repo-path", "."],
    ["shard", "attempts", SHARD, "--json"],
    ["verdict", "--task", TASK, "--json"],
])
def test_the_commands_answer_the_same_without_loading_the_history(tmp_path, monkeypatch, command) -> None:
    _write(tmp_path, "\n".join([MISS, HIT, MISS, OSN, HIT.replace('"t"', '"later"'), MISS]) + "\n")
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    fast = CliRunner().invoke(cli, command)

    def refuse(*_args, **_kwargs):
        raise AssertionError("the whole history was loaded")

    with monkeypatch.context() as patch:
        patch.setattr(store, "load_history", refuse)
        assert CliRunner().invoke(cli, command).output == fast.output

    def unsure(*_args, **_kwargs):
        raise store.KeySearchUnsureError("test")

    monkeypatch.setattr(store, "find_records_holding", unsure)
    whole = CliRunner().invoke(cli, command)
    assert (whole.output, whole.exit_code) == (fast.output, fast.exit_code)
    assert TASK in fast.output or SHARD in fast.output


@pytest.mark.parametrize("command", [
    ["wrap", "claude", "--dry-run", "--task", "t", "--shard", SHARD, "--", "claude"],
    ["import", "claude", "--dry-run", "--json", "--task", "t", "--shard", SHARD],
])
def test_a_new_attempt_finds_its_shard_without_loading_the_history(tmp_path, monkeypatch, command) -> None:
    def refuse(*_args, **_kwargs):
        raise AssertionError("the whole history was loaded")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(store, "load_history", refuse)
    attempts: list[int] = []
    resolve = run_attempt.resolve_shard_for_attempt

    def noting(*args):
        shard_id, number = resolve(*args)
        attempts.append(number)
        return shard_id, number

    monkeypatch.setattr(run_attempt, "resolve_shard_for_attempt", noting)
    earlier = [line for line in (MISS, HIT, MISS, HIT) if json.loads(line).get("shard_id") == SHARD]
    _write(tmp_path, "\n".join([MISS, HIT, MISS, HIT]) + "\n")
    result = CliRunner().invoke(cli, command)
    assert result.exit_code == 0, result.output
    assert attempts == [len(earlier) + 1] and len(earlier) > 0
    _write(tmp_path, MISS + "\n")
    unknown = CliRunner().invoke(cli, command)
    assert unknown.exit_code == 2 and "No existing Shard" in unknown.output
