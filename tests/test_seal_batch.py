"""Sealing many Receipts through one ``SealBatch`` ends as sealing each on its own does."""

from __future__ import annotations

import json
import os
import random
import shutil
import time

import pytest

from openshard.history import receipt_signing as rs
from openshard.history import seal_batch as sb
from openshard.history.shard_hash import compute_shard_hash
from openshard.verification import post_session as ps

IDS = [f"rcpt_{n:032x}" for n in range(1, 9)]
OLD = time.time() - 3600


@pytest.fixture(autouse=True)
def _own_home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENSHARD_HOME", str(tmp_path / "home"))


def _record(rid: str, note: str = "", **extra) -> dict:
    entry = {"receipt_id": rid, "run_id": f"run-{rid[-2:]}", "shard_id": f"shard-{rid[-2:]}", "task": "t",
             "timestamp": "2026-12-01T00:00:00Z", "note": note, **extra}
    entry["content_hash"] = compute_shard_hash(entry)
    return entry


def _write(path, lines: list[str], *, settled: bool = True) -> None:
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    if settled:
        os.utime(path, (OLD, OLD))


def _account(directory, *, seals: int = 1) -> list[dict]:
    directory.mkdir(parents=True)
    entries = [_record(rid) for rid in IDS]
    _write(directory / "runs.jsonl", [json.dumps(e) for e in entries])
    for i, entry in enumerate(entries):
        previous: list[dict] = []
        for _ in range(seals):
            projection = rs.projection_digest(rs.receipt_projection(entry, i, []))
            outcome = rs._write_seal(directory, entry["receipt_id"], entry, rs.record_digest(entry), projection,
                                     reason="imported", previous=previous)
            previous = [outcome.envelope]
    return entries


def _summary(outcome: rs.SealOutcome, lines: list[dict]) -> tuple:
    """What a seal decided and names, without the parts that differ between any two seals (salts, time, signature)."""
    decoded = rs.envelope_payload(outcome.envelope) if outcome.envelope else None
    subjects = {s["name"]: s["digest"] for s in decoded[1]["subject"] if "fields" not in s["name"]} if decoded else None
    mine = rs.seals_for(lines, outcome.receipt_id)
    return outcome.status, outcome.reason, subjects, len(mine), rs.chain_problems(mine)


def _disturb(rng: random.Random, directory) -> None:
    """What another process or a person may do to the files between two Receipts."""
    runs, rid = directory / "runs.jsonl", rng.choice(IDS)
    lines = runs.read_text(encoding="utf-8").splitlines()
    settled = rng.random() < 0.7
    kind = rng.randrange(9)
    if kind == 0:
        _write(runs, [*lines, json.dumps(_record(rid, note=str(rng.random())))], settled=settled)
    elif kind == 1:  # edited after it was hashed
        _write(runs, [ln.replace('"task": "t"', '"task": "u"') if rid in ln else ln for ln in lines], settled=settled)
    elif kind == 2:
        _write(runs, [ln for ln in lines if rid not in ln], settled=settled)
    elif kind == 3:
        odd = rng.choice([json.dumps({"task": rid}), "{torn " + json.dumps(rid), f'{{"receipt_id": "\\u0072{rid[1:]}"}}',
                          json.dumps({"receipt_id": rid, "note": "\u00e9\u2028"}, ensure_ascii=False)])
        _write(runs, [*lines, odd], settled=settled)
    elif kind == 4:
        entry = _record(rid)
        del entry["shard_id"]
        entry["content_hash"] = compute_shard_hash(entry)
        _write(runs, [*lines, json.dumps(entry)], settled=settled)
    elif kind == 5:
        with (directory / ps.ATTESTATIONS_FILENAME).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"kind": ps.KIND_POST_SESSION, "receipt_id": rid, "attestation_id": "vat_x",
                                 "created_at": "2026-12-02T00:00:00Z", "verification": {"status": "passed"}}) + "\n")
    elif kind == 6:
        rs._note_not_signed(directory, rid, "seal_failed:Test")
    elif kind == 7:
        sidecar = rs.sidecar_path(directory)
        sidecar.write_text("".join(sidecar.read_text(encoding="utf-8").splitlines(keepends=True)[1:]), encoding="utf-8")
    else:
        with rs.sidecar_path(directory).open("a", encoding="utf-8") as fh:
            fh.write('{"torn')


@pytest.mark.parametrize("seed", range(40))
def test_a_batch_seals_what_single_calls_seal(tmp_path, seed):
    one, many = tmp_path / "one" / ".openshard", tmp_path / "many" / ".openshard"
    entries = {e["receipt_id"]: e for e in _account(one)}
    shutil.copytree(one, many)
    batch = sb.SealBatch(many)
    order = random.Random(seed)
    for step in range(14):
        rid = order.choice(IDS)
        if order.random() < 0.5:
            for directory in (one, many):
                _disturb(random.Random(f"{seed}/{step}"), directory)
        sync = f"{order.randrange(2):064x}"
        wanted = entries[rid]["content_hash"]
        alone = rs.seal_for_sync(one, rid, record_hash=wanted, sync_sha256=sync)
        batched = rs.seal_for_sync(many, rid, record_hash=wanted, sync_sha256=sync, batch=batch)
        assert _summary(batched, rs.read_sidecar(many)) == _summary(alone, rs.read_sidecar(one))


def test_a_batch_reads_each_file_once(tmp_path, monkeypatch):
    directory = tmp_path / ".openshard"
    entries = _account(directory)
    _write(directory / ps.ATTESTATIONS_FILENAME, [])
    calls = {"history": 0, "seals": 0, "single": 0}

    def counted(name, function):
        def call(*args, **kwargs):
            calls[name] += 1
            return function(*args, **kwargs)
        return call

    monkeypatch.setattr(sb, "_record_lines", counted("history", sb._record_lines))
    monkeypatch.setattr(rs, "read_sidecar", counted("seals", rs.read_sidecar))
    monkeypatch.setattr(rs, "_find_stored", counted("single", rs._find_stored))
    batch = sb.SealBatch(directory)
    for entry in entries:
        outcome = rs.seal_for_sync(directory, entry["receipt_id"], record_hash=entry["content_hash"],
                                   sync_sha256="0" * 64, batch=batch)
        assert outcome.status == "sealed"
    assert calls == {"history": 1, "seals": 1, "single": 0}


def test_a_history_written_a_moment_ago_is_not_remembered(tmp_path):
    directory = tmp_path / ".openshard"
    _account(directory)
    batch = sb.SealBatch(directory)
    assert batch.record(IDS[0]) is not None
    os.utime(directory / "runs.jsonl")
    assert batch.record(IDS[0]) is None
