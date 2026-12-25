"""``openshard history`` reads each file once per listing and still checks every row it shows."""

from __future__ import annotations

import base64
import copy
import json
import random
from pathlib import Path

import pytest
from click.testing import CliRunner

from openshard.cli import main as cli_main
from openshard.history import query as q
from openshard.history import receipt_keys as rk
from openshard.history import receipt_signing as rs
from openshard.history import receipt_verify as rv
from openshard.history import store
from openshard.history.jsonl_store import append_jsonl
from openshard.history.receipt_identity import new_receipt_id
from openshard.history.shard_hash import compute_shard_hash
from openshard.history.shard_schema import SHARD_BLOCKED_FIELDS, coerce_shard_entry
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


# ---------------------------------------------------------------------------
# One load, and only the shown Shards coerced and hash-checked
# ---------------------------------------------------------------------------

GROUPING_FIELDS = {"shard_id", "timestamp", "attempt_number", "repo_identity", "repo_name", "workspace_path"}


def _awkward_history(repo: Path) -> None:
    """Records the loader, the coercion or the grouping treats specially, some of them sealed."""
    _seal_history(repo)
    plain = _record(1, receipt_id=None)
    no_hash = {k: v for k, v in _record(11).items() if k != "content_hash"}
    entries = [
        _record(8, shard_id="retried", verification_passed=False),
        _record(9, shard_id="retried", attempt_number=2, raw_prompt="SECRET", capture={"raw_output": "SECRET"},
                metadata={"path": "/abs/x", "n": 1, "deep": {"a": 1}}),
        _record(8, shard_id="retried", attempt_number="3", repo_name="Beta"),
        {**_record(10), "task": "edited after hashing"},
        no_hash,
        {**_record(12), "_integrity_as_stored": "valid", "task": "forged marker"},
        _stamped({k: v for k, v in _record(13).items() if k not in ("shard_id", "schema_version")}),
        _stamped({**plain, "shard_id": None, "timestamp": None}),
        _stamped({**plain, "shard_id": "", "timestamp": {"raw_prompt": "SECRET"}}),
        _stamped({**plain, "shard_id": ["x"], "timestamp": [1], "attempt_number": None}),
        _record(14, some_future_key={"a": [{"transcript": "SECRET"}]}, repo_identity="github.com/o/Alpha"),
        _record(15, repo_name={"raw_prompt": "x"}, workspace_path="C:\\src\\gamma\\"),
        _record(16, review_checks=[{"status": "failed"}], raw_diff="SECRET"),
    ]
    with _runs(repo).open("a", encoding="utf-8") as fh:
        fh.write("\n   \n{broken\n[1, 2]\nnull\n\"text\"\n")
        fh.writelines(json.dumps(e) + "\n" for e in entries)


@pytest.mark.parametrize("repo_filter", [None, "alpha", "BETA", "o/alpha", "gamma", "nowhere"])
def test_a_page_of_stored_records_is_the_page_of_a_full_load(repo, repo_filter):
    _awkward_history(repo)
    stored = load_history(_runs(repo), coerce=False)
    held = copy.deepcopy(stored)
    for limit in (None, 0, 1, 2, 3, 10, 1000):
        assert q.recent_shards(limit=limit, repo=repo_filter, repo_path=repo, stored=stored) == q.recent_shards(
            limit=limit, repo=repo_filter, repo_path=repo)
    assert stored == held


def test_an_empty_history_gives_an_empty_page(repo):
    assert q.recent_shards(repo_path=repo, stored=[]) == q.recent_shards(repo_path=repo)


def test_grouping_reads_only_fields_that_coercion_leaves_alone(repo):
    _awkward_history(repo)
    read: set = set()

    class Spy(dict):
        def get(self, key, default=None):
            read.add(key)
            return super().get(key, default)

        def _not_expected(self, *_args):
            raise AssertionError("grouping reads records with .get() only")

        __getitem__ = __contains__ = __iter__ = keys = values = items = _not_expected

    groups = q._groups_of([Spy(e) for e in load_history(_runs(repo), coerce=False)], repo)
    q._in_repo(groups, "nowhere")
    assert read == GROUPING_FIELDS
    assert not GROUPING_FIELDS & (SHARD_BLOCKED_FIELDS | {"metadata", "schema_version", "content_hash"})
    rng = random.Random(5)
    values = [None, True, 0, -1, 2.5, "", "x", " /abs/x ", "api_key: z", "2026-10-01T00:00:00Z", "\x00"]
    for _ in range(500):
        entry = {f: rng.choice(values) for f in GROUPING_FIELDS if rng.random() < 0.8}
        entry |= {rng.choice(sorted(SHARD_BLOCKED_FIELDS)): "x", "metadata": {"k": rng.choice(values)}}
        coerced = coerce_shard_entry(entry, stamp_hash=False)
        assert {f: coerced[f] for f in GROUPING_FIELDS & coerced.keys()} == {
            f: entry[f] for f in GROUPING_FIELDS & entry.keys()}


@pytest.mark.parametrize("args", [(), ("--json",)])
def test_history_loads_once_and_hash_checks_only_what_it_shows(repo, monkeypatch, args):
    _awkward_history(repo)
    reads = _count(monkeypatch, store, "_read_settled")
    coerced = _count(monkeypatch, store, "coerce_shard_entry")
    result = CliRunner().invoke(cli_main.cli, ["history", "--limit", "2", *args])
    assert result.exit_code == 0, result.output
    assert len(reads) == 1
    assert len(coerced) == 2  # the page's two Shards have one attempt each


def test_integrity_is_the_verdict_over_the_stored_record(repo):
    _awkward_history(repo)
    stored = load_history(_runs(repo), coerce=False)
    page = q.recent_shards(limit=None, repo_path=repo, stored=stored)
    verdicts = {i.receipt.task_short: i.receipt.integrity_status for i in page.items}
    assert verdicts["edited after hashing"] == verdicts["forged marker"] == "mismatch"
    assert verdicts["task 11"] == "missing"
    assert verdicts["task 16"] == "valid"  # although a blocked field is stripped for display
    result = CliRunner().invoke(cli_main.cli, ["history", "--limit", "100", "--json"])
    assert result.exit_code == 0 and "SECRET" not in result.output
    rows = {r["receipt_id"]: r["signature_status"] for r in json.loads(result.output)["shards"] if r["receipt_id"]}
    assert rows and rows == {
        e["receipt_id"]: rv.signature_status(_runs(repo), e, i) for i, e in enumerate(stored)
        if e.get("receipt_id") in rows}
