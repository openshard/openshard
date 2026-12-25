"""``openshard history`` reads each file once per listing and still checks every row it shows."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from openshard.history import receipt_keys as rk
from openshard.history import receipt_signing as rs
from openshard.history import receipt_verify as rv
from openshard.history.jsonl_store import append_jsonl
from openshard.history.receipt_identity import new_receipt_id
from openshard.history.shard_hash import compute_shard_hash
from openshard.history.store import amend_latest_record, load_history


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    monkeypatch.delenv(rs.DISABLE_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".openshard").mkdir()
    return tmp_path


def _runs(repo: Path) -> Path:
    return repo / ".openshard" / "runs.jsonl"


def _stamped(entry: dict) -> dict:
    entry = {k: v for k, v in entry.items() if k != "content_hash"}
    return {**entry, "content_hash": compute_shard_hash(entry)}


def _record(n: int, **extra) -> dict:
    return _stamped({
        "schema_version": "1.2", "timestamp": f"2026-10-{n:02d}T10:00:00Z", "run_id": f"run-{n}",
        "task": f"task {n}", "workflow": "import", "receipt_id": new_receipt_id(), "shard_id": f"shard_{n:04d}",
        "repo_name": "alpha", **extra,
    })


def _rewrite(path: Path, change) -> None:
    lines = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()]
    change(lines)
    path.write_text("".join(json.dumps(ln) + "\n" for ln in lines), encoding="utf-8")


def _seal_history(repo: Path) -> None:
    """Eight Receipts whose seals cover every outcome a row can have."""
    runs, sidecar = _runs(repo), rs.sidecar_path(repo / ".openshard")
    append_jsonl(runs, _record(1))
    rk.rotate_key()  # the first seal's key is retired, and later revoked before a seal claims to be made
    for n in range(2, 6):
        append_jsonl(runs, _record(n))
    amend_latest_record(runs, "note", lambda r: r.__setitem__("note", "one"))
    append_jsonl(runs, _record(6))
    amend_latest_record(runs, "note", lambda r: r.__setitem__("note", "two"))

    def tamper_records(lines):
        lines[1]["task"] = "edited"  # content_hash and seal both disagree
        lines[2] = _stamped({**lines[2], "task": "edited and stamped again"})  # only the seal disagrees

    def tamper_seals(lines):
        lines[3]["signatures"][0]["sig"] = base64.b64encode(b"\0" * 64).decode()
        del lines[-2]  # Receipt 6 loses its first seal: broken chain
        lines += [rs._not_signed_line(new_receipt_id(), "x"), {"payloadType": rs.PAYLOAD_TYPE, "payload": "%"}]

    _rewrite(runs, tamper_records)
    _rewrite(sidecar, tamper_seals)
    append_jsonl(runs, _record(7, receipt_id=None))
    with sidecar.open("a", encoding="utf-8") as fh:
        fh.write("{torn\n[1]\n\n")
    retired = next((rk.keys_dir() / rk.RETIRED_DIRNAME).glob("*.pub"))
    keyid = json.loads(retired.read_text())["keyid"]
    (rk.keys_dir() / rk.REVOCATIONS_FILENAME).write_text(json.dumps({keyid: "2020-01-01T00:00:00+00:00"}))


def _rows(repo: Path) -> list[dict]:
    return [{"receipt_id": e.get("receipt_id")} for e in load_history(_runs(repo), coerce=False)] + [
        {"receipt_id": new_receipt_id()}, {}]


def _row_by_row(repo: Path) -> list[dict | None]:
    """Each row checked on its own, reading every file again."""
    stored = load_history(_runs(repo), coerce=False)
    return [rv.signature_status(_runs(repo), e, i) if e.get("receipt_id") else None
            for i, e in enumerate(stored)] + [None, None]


def _count(monkeypatch, module, name: str) -> list:
    calls: list = []
    real = getattr(module, name)
    monkeypatch.setattr(module, name, lambda *a, **k: (calls.append(a), real(*a, **k))[1])
    return calls


# ---------------------------------------------------------------------------
# Signature status
# ---------------------------------------------------------------------------


def test_every_row_gets_the_status_of_a_check_on_its_own(repo):
    _seal_history(repo)
    rows = _rows(repo)
    rv.attach_signature_status(rows, _runs(repo))
    statuses = [r["signature_status"] for r in rows]
    assert statuses == _row_by_row(repo)
    assert [s and (s["verdict"], s["reason"]) for s in statuses] == [
        ("invalid", "key_revoked"), ("invalid", "record_changed"), ("invalid", "record_changed"),
        ("invalid", "bad_signature"), ("verified", "ok"), ("invalid", "chain_broken"), None, None, None]


def test_a_missing_keyring_reads_the_same(repo):
    _seal_history(repo)
    for path in rk.keys_dir().rglob("*"):
        if path.is_file():
            path.unlink()
    rows = _rows(repo)
    rv.attach_signature_status(rows, _runs(repo))
    assert [r["signature_status"] for r in rows] == _row_by_row(repo)
    assert rows[4]["signature_status"]["reason"] == "public_key_not_available"
    assert not (rk.keys_dir() / rk.PRIVATE_KEY_FILENAME).exists()


def test_seals_attestations_and_keys_are_read_once_and_every_row_is_checked(repo, monkeypatch):
    _seal_history(repo)
    rows = _rows(repo)
    reads = [_count(monkeypatch, rs, "read_sidecar"), _count(monkeypatch, rs, "_attestations"),
             _count(monkeypatch, rk, "keyring")]
    checks = _count(monkeypatch, rs, "verify_envelope")
    rv.attach_signature_status(rows, _runs(repo))
    assert [len(r) for r in reads] == [1, 1, 1]
    assert len(checks) == 7  # one per seal: Receipt 5 has two, every other sealed Receipt one


def test_nothing_is_read_when_no_row_names_a_stored_receipt(repo, monkeypatch):
    _seal_history(repo)
    keyring = _count(monkeypatch, rk, "keyring")
    rows = [{"receipt_id": new_receipt_id()}]
    rv.attach_signature_status(rows, _runs(repo))
    assert rows[0]["signature_status"] is None and keyring == []


def test_a_failed_shared_read_is_reported_per_row(repo, monkeypatch):
    _seal_history(repo)
    monkeypatch.setattr(rs, "read_sidecar", lambda _dir: (_ for _ in ()).throw(RuntimeError("unreadable")))
    rows = _rows(repo)
    rv.attach_signature_status(rows, _runs(repo))
    assert [r["signature_status"] for r in rows] == _row_by_row(repo)
    assert rows[0]["signature_status"]["reason"] == "check_failed"
