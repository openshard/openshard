"""Later evidence is joined onto a listing through one index, and an idle sync pass builds nothing twice.

The index only narrows what ``evidence_for_entry`` looks at. These tests hold
it to the answer the whole list gives, on histories no writer would produce,
and count the work instead of timing it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from openshard.history import query
from openshard.history.shard_hash import compute_shard_hash
from openshard.history.store import load_history
from openshard.sync import client, config
from openshard.sync import evidence as sync_evidence
from openshard.sync.transport import RecordingPlatformTransport
from openshard.verification import post_session as ps
from tests.capture_fixtures import _make_repo
from tests.test_verification_sync import (
    ENDPOINT,
    KEY,
    ORG,
    RUNS,
    _agent_session,
    _ci,
    _rerun,
    _rerun_dict,
)

COUNT = 12


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _make_repo(tmp_path / "widget")


@pytest.fixture
def env(tmp_path: Path) -> dict:
    env = {"OPENSHARD_HOME": str(tmp_path / "home"), "PATH": os.environ.get("PATH", "")}
    config.save_link(endpoint=ENDPOINT, organisation_id=ORG, api_key=KEY, env=env)
    return env


@pytest.fixture(autouse=True)
def _fresh_process(monkeypatch):
    monkeypatch.setattr(client, "_DECIDED_EVIDENCE", {})


def _history(repo: Path, count: int = COUNT) -> list[dict]:
    """*count* receipts copied from one real session, each with one re-run."""
    first = _agent_session(repo)
    entries = []
    for i in range(count):
        entry = {**first, "receipt_id": f"rcpt_{i:032x}", "run_id": f"run-{i}", "shard_id": f"shard-20260930-{i:04d}"}
        entry["content_hash"] = compute_shard_hash(entry)
        entries.append(entry)
    (repo / RUNS).write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    for i, entry in enumerate(entries):
        _rerun(repo, entry, "passed" if i % 3 else "failed")
    return entries


def _awkward() -> tuple[list[dict], list]:
    ids = [None, "", "r1", "r2", "R1", " r1", 1, True, ["r1"], {"a": 1}]
    entries: list[dict] = [{}] + [{"receipt_id": r, "run_id": u} for r in ids for u in ids]
    base = _rerun_dict({"receipt_id": "r1", "run_id": "r1"})
    items: list = [None, "r1", 7, []]
    for n in range(3):  # retries and duplicates, interleaved
        for r in ids:
            for u in ids:
                items.append({**base, "receipt_id": r, "run_id": u, "attestation_id": f"vat_{len(items):032x}", "n": n})
    items += [{k: v for k, v in base.items() if k != missing} for missing in ("receipt_id", "run_id", "verification")]
    items += [{**base, "receipt_id": "r2"}] * (ps.MAX_EVIDENCE + 5)  # more than one receipt shows
    return entries, items


def test_the_index_gives_every_entry_what_the_whole_list_gives():
    entries, items = _awkward()
    index = ps.AttestationIndex(items)
    joined = 0
    for entry in entries:
        expected = ps.evidence_for_entry(entry, items)
        assert ps.evidence_for_entry(entry, index.naming(entry)) == expected
        assert ps.latest_for_entry(entry, index.naming(entry)) == ps.latest_for_entry(entry, items)
        joined += bool(expected)
    assert joined > 20


def test_what_an_index_finds_is_still_filtered():
    found = ps.AttestationIndex([{"receipt_id": "r1"}]).naming({"receipt_id": "r1"})
    assert ps.evidence_for_entry({"receipt_id": "r2"}, found) == []


def test_a_listing_checks_each_attestation_once(repo, monkeypatch):
    entries = _history(repo)
    expected = [ps.latest_for_entry(e, ps.load_attestations(repo / ".openshard")) for e in reversed(entries)]
    checked = []
    real = ps._names_entry
    monkeypatch.setattr(ps, "_names_entry", lambda entry, item: checked.append(1) or real(entry, item))

    page = query.recent_shards(limit=None, repo_path=repo)
    assert len(checked) == COUNT
    found = {item.receipt.shard_id: item.receipt.post_session_verification for item in page.items}
    assert found == {e["shard_id"]: post for e, post in zip(reversed(entries), expected, strict=True)}
    assert all(found.values())


def test_a_long_lived_reader_sees_an_attestation_added_later(repo):
    [entry] = _history(repo, 1)
    cache = query.HistoryCache()
    before = query.list_shards(repo_path=repo, cache=cache)
    _ci(repo, entry, "success")
    after = query.get_receipt(entry["shard_id"], repo_path=repo, cache=cache)
    assert len(before) == 1
    assert [e["kind"] for e in after.post_session_verification["evidence"]] == [ps.KIND_POST_SESSION, ps.KIND_CI]


@pytest.fixture
def built(monkeypatch) -> list[str]:
    """The receipt ids an evidence envelope was built for."""
    seen: list[str] = []
    real = sync_evidence.build_evidence_envelope

    def build(entry, *args, **kwargs):
        seen.append(entry["receipt_id"])
        return real(entry, *args, **kwargs)

    monkeypatch.setattr(sync_evidence, "build_evidence_envelope", build)
    return seen


def _settle(repo: Path, env: dict, built: list[str]) -> RecordingPlatformTransport:
    """Flush until everything is hosted and the evidence is known to be decided."""
    sender = RecordingPlatformTransport()
    assert client.flush(repo, env=env, transport=sender).evidence_recorded == COUNT
    client.flush(repo, env=env, transport=sender)
    built.clear()
    return sender


def test_an_idle_pass_builds_no_evidence_again(repo, env, built):
    entries = _history(repo)
    sender = RecordingPlatformTransport()
    client.flush(repo, env=env, transport=sender)
    assert sender.evidence_envelopes == [
        sync_evidence.build_evidence_envelope(
            e, i, ps.load_attestations(repo / ".openshard"), core_version=client._version())
        for i, e in enumerate(load_history(repo / RUNS))
    ]
    assert len(entries) == COUNT
    built.clear()
    assert client.flush(repo, env=env, transport=sender).evidence_sent == 0
    assert len(built) == COUNT  # the first idle pass still compares every envelope
    built.clear()
    assert client.flush(repo, env=env, transport=sender).evidence_sent == 0
    assert built == []


def test_only_the_receipt_with_new_evidence_is_built_and_sent(repo, env, built):
    entries = _history(repo)
    sender = _settle(repo, env, built)
    _ci(repo, entries[4], "success")
    assert client.flush(repo, env=env, transport=sender).evidence_recorded == 1
    assert built == [entries[4]["receipt_id"]]
    assert sender.evidence_envelopes[-1]["state"]["basis"] == "ci"


def test_a_changed_attestation_line_or_a_new_core_is_compared_again(repo, env, built, monkeypatch):
    _history(repo)
    _settle(repo, env, built)
    path = ps.attestations_path(repo)
    path.write_text("".join(path.read_text(encoding="utf-8").splitlines(keepends=True)[1:]), encoding="utf-8")
    client.flush(repo, env=env, transport=RecordingPlatformTransport())
    assert len(built) == 1
    built.clear()
    monkeypatch.setattr(client, "_version", lambda: "99.0.0")
    client.flush(repo, env=env, transport=RecordingPlatformTransport())
    assert len(built) == COUNT


def test_a_lost_outbox_sends_everything_again(repo, env, built):
    from openshard.sync import outbox

    _history(repo)
    _settle(repo, env, built)
    outbox.outbox_path(repo).unlink()
    report = client.flush(repo, env=env, transport=RecordingPlatformTransport())
    assert (report.created, report.evidence_recorded) == (COUNT, COUNT)


def test_a_record_its_hash_does_not_vouch_for_is_always_compared(repo, env, built):
    entries = _history(repo)
    entries[2]["task"] = "edited after it was hashed"
    entries[5].pop("content_hash")
    (repo / RUNS).write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    _settle(repo, env, built)
    client.flush(repo, env=env, transport=RecordingPlatformTransport())
    assert built == [entries[2]["receipt_id"], entries[5]["receipt_id"]]


def test_the_record_of_decided_evidence_stays_bounded(monkeypatch):
    monkeypatch.setattr(client, "_MAX_DECIDED_EVIDENCE", 3)
    for i in range(10):
        client._remember_decided(f"k{i}", "sha256:x")
        assert len(client._DECIDED_EVIDENCE) <= 3
    assert client._already_decided("k9", {"evidence_hash": "sha256:x"})
    assert not client._already_decided("k9", {"evidence_hash": "sha256:y"})
    assert not client._already_decided("k9", {}) and not client._already_decided(None, {})
