"""Looking up one Receipt by id parses only the lines of ``runs.jsonl`` that hold the id.

``history.store.last_record_with_id`` must find the record a whole
``load_history`` finds for any file: ``verify``, ``usage show`` and re-sealing
all act on the record it returns.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.history import receipt_signing as rs
from openshard.history import store
from openshard.history.receipt_identity import stored_receipt_id
from openshard.history.shard_hash import compute_shard_hash
from openshard.history.store import last_record_with_id, load_history
from openshard.verification.post_session import evidence_for_entry

RID = "rcpt_" + "a" * 32
OTHER = "rcpt_" + "b" * 32


def _rec(rid: object = OTHER, **extra) -> dict:
    entry = {"schema_version": "1.2", "timestamp": "2026-10-18T10:00:00Z", "task": "t", "executor": "native",
             "receipt_id": rid, "shard_id": "shard-20261018-0001", "run_id": "run-1", **extra}
    entry["content_hash"] = compute_shard_hash(entry)
    return entry


def _escaped(text: str, value: str) -> str:
    """*text* with *value* spelled in JSON escapes, as another program could write it."""
    return text.replace(value, "".join(f"\\u{ord(c):04x}" for c in value))


HIT = json.dumps(_rec(RID))
MISS = json.dumps(_rec())
PIECES = [
    HIT, MISS, HIT[:60], HIT[50:], "junk", "", "  ", "[1]", "{}", "null", "\ufeff",
    json.dumps(_rec(RID, shard_id=None)), json.dumps(_rec(RID, shard_id="")), json.dumps(_rec(RID, shard_id=7)),
    json.dumps(_rec(task=RID)), json.dumps(_rec(note={"receipt_id": RID})), json.dumps(_rec(shard_id=RID)),
    json.dumps(_rec(None, run_id=RID)), json.dumps(_rec(7)), json.dumps(_rec(RID, x="Q")).replace("Q", "a\u2028b"),
    _escaped(HIT, RID), _escaped(HIT, "receipt_id"), HIT.replace("native", "changed"),
    HIT[:-1] + f', "receipt_id": "{OTHER}"}}', MISS[:-1] + f', "receipt_id": "{RID}"}}',
]
SEPARATORS = ["\n"] * 6 + ["\r\n", "\r", "\x0b", "\x1c", "\x85", "\u2028", " "]
REFS = [RID, OTHER, "run-1", "shard-20261018-0001", "rcpt_unknown", "a", "caf\u00e9", 'x"y', " "]


def _random_history(rng: random.Random) -> str:
    return "".join(rng.choice(PIECES) + rng.choice(SEPARATORS) for _ in range(rng.randrange(8)))


def _write(tmp_path: Path, content: str | bytes) -> Path:
    runs = tmp_path / ".openshard" / "runs.jsonl"
    runs.parent.mkdir(parents=True, exist_ok=True)
    runs.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return runs


def _by_whole_load(runs: Path, ref: str) -> tuple[int, dict] | None:
    matches = [(i, e) for i, e in enumerate(load_history(runs, coerce=False))
               if ref in (e.get("receipt_id"), e.get("shard_id"), e.get("run_id"))]
    return matches[-1] if matches else None


def test_it_finds_what_a_whole_load_finds_on_random_histories(tmp_path) -> None:
    rng, found = random.Random(11), 0
    for _ in range(600):
        runs = _write(tmp_path, _random_history(rng))
        for ref in REFS:
            expected, got = _by_whole_load(runs, ref), last_record_with_id(runs, ref)
            if expected is None:
                assert got is None
                continue
            found += 1
            assert got is not None
            index, record = got
            assert record == expected[1] and list(record) == list(expected[1])
            if index is None:
                assert record["shard_id"], "a record without a shard id is named by its index"
            else:
                assert index == expected[0]
    assert found > 500


def test_reseal_picks_the_receipts_a_whole_load_picks(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(rs, "signing_enabled", lambda _dir: True)
    resealed: list[str] = []
    monkeypatch.setattr(rs, "_guarded", lambda _dir, rid, _seal: resealed.append(rid))
    rng, hits = random.Random(12), 0
    attestations = [{"receipt_id": RID}, {"receipt_id": OTHER}, {"receipt_id": RID, "run_id": "run-1"},
                    {"run_id": "run-1"}, {"run_id": RID}, {"receipt_id": 7}, {"receipt_id": "nonsense"}, {}]
    for _ in range(300):
        runs = _write(tmp_path, _random_history(rng))
        for attestation in attestations:
            named = [rid for e in load_history(runs, coerce=False)
                     if (rid := stored_receipt_id(e)) and evidence_for_entry(e, [attestation])]
            resealed.clear()
            rs.reseal_after_attestation(runs.parent, attestation)
            assert resealed == list(dict.fromkeys(named))
            hits += bool(named)
    assert hits > 100


def test_no_history(tmp_path) -> None:
    assert last_record_with_id(tmp_path / "none" / "runs.jsonl", RID) is None
    assert not (tmp_path / "none").exists()


def test_bytes_that_are_not_utf8_raise_as_a_whole_load_does(tmp_path) -> None:
    runs = _write(tmp_path, b"\xff\n" + HIT.encode() + b"\n")
    for read in (lambda: load_history(runs), lambda: last_record_with_id(runs, RID)):
        with pytest.raises(UnicodeDecodeError):
            read()


@pytest.mark.parametrize("command", [
    ["usage", "show", "--json", "--receipt", RID],
    ["verify", "--dry-run", "--json", "--receipt", RID],
    ["verify", "--signature", "--json", "--receipt", RID],
])
def test_commands_given_an_id_never_load_the_whole_history(tmp_path, monkeypatch, command) -> None:
    _write(tmp_path, "\n".join([MISS] * 5 + [HIT] + [MISS] * 5) + "\n")
    monkeypatch.chdir(tmp_path)
    expected = CliRunner().invoke(cli, command)
    assert RID in expected.output

    def refuse(*_args, **_kwargs):
        raise AssertionError("the whole history was loaded")

    monkeypatch.setattr(store, "load_history", refuse)
    got = CliRunner().invoke(cli, command)
    assert got.exception is None or isinstance(got.exception, SystemExit)
    assert (got.exit_code, RID in got.output) == (expected.exit_code, True)
