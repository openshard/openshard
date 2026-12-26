"""Sending one named Receipt reads only its records, and sends what reading the whole history would."""

from __future__ import annotations

import json
import shutil

import pytest

from openshard.adapters.cursor_usage import ENV_ADMIN_API_KEY, ENV_API_KEY
from openshard.history import store
from openshard.sync import client, outbox
from openshard.sync.transport import RecordingPlatformTransport
from tests.test_cursor_usage import _cursor_session
from tests.test_sync_flush_reuse import _append_copy, _record_usage, env, repo  # noqa: F401
from tests.test_verification_sync import RUNS, _rerun

_TIMES = ("synced_at", "updated_at", "evidence_at", "usage_at", "at")


def _pass(root, env, rid, **kwargs):  # noqa: F811
    """What one pass for *rid* sent, reported about it and left in the outbox, less the clock and the signature."""
    sender = RecordingPlatformTransport()
    report = client.flush(root, env=env, transport=sender, receipt_ids=frozenset({rid}), **kwargs)
    sealed = [envelope.pop("seal", None) is not None for envelope in sender.envelopes]
    left = {r: {k: v for k, v in rec.items() if k not in _TIMES} for r, rec in outbox.load_outbox(root).items()}
    counts = {k: v for k, v in report.to_dict().items() if k in (
        "sent", "created", "pending", "evidence_sent", "evidence_recorded", "usage_sent", "stopped")}
    return sender.envelopes, sender.evidence_envelopes, sender.usage_envelopes, sealed, left, counts


def _history(repo) -> list[dict]:  # noqa: F811
    entry = _cursor_session(repo, ended=True)
    records = [entry, *(_append_copy(repo, entry) for _ in range(4))]
    with (repo / RUNS).open("a", encoding="utf-8") as handle:
        other = {**records[1], "receipt_id": records[2]["receipt_id"], "task": f"about {records[1]['receipt_id']}"}
        handle.write(json.dumps(other) + "\n{torn\n")  # a second record of one Receipt, edited by hand
    return records


@pytest.mark.parametrize("extra", ["", "{\"task\": \"no ids\"}\n", "{\"task\": \"caf\u00e9\"}\n"])
def test_one_receipt_is_sent_as_with_the_whole_history(repo, env, tmp_path, extra):  # noqa: F811
    records = _history(repo)
    with (repo / RUNS).open("a", encoding="utf-8") as handle:
        handle.write(extra)
    whole = tmp_path / "whole" / repo.name
    for step in ("send", "again", "later evidence", "amended"):
        if step == "later evidence":
            _rerun(repo, records[0])
            _rerun(repo, records[3])
            _record_usage(repo, records[0])
        if step == "amended":
            store.amend_latest_record(repo / RUNS, "note", lambda record: record.__setitem__("note", "reviewed"))
        shutil.rmtree(whole, ignore_errors=True)
        shutil.copytree(repo, whole)
        for record in records:
            rid = record["receipt_id"]
            got, expected = _pass(repo, env, rid), _pass(whole, env, rid, reuse={})
            assert got == expected, (step, rid)
        if step == "send":
            assert got[0] and got[5]["created"] == 1


def _parsed(monkeypatch) -> list:
    loads: list = []
    real = store.load_history
    monkeypatch.setattr(client, "load_history", lambda *a, **k: loads.append(a) or real(*a, **k))
    return loads


def test_only_the_named_receipt_is_read(repo, env, monkeypatch):  # noqa: F811
    records = _history(repo)
    loads = _parsed(monkeypatch)
    monkeypatch.setattr(store, "load_history", lambda *a, **k: pytest.fail("the whole history was read"))
    assert _pass(repo, env, records[3]["receipt_id"])[5]["created"] == 1
    assert loads == []


@pytest.mark.parametrize("name", ["OPENSHARD_CODEX_USAGE", ENV_API_KEY, ENV_ADMIN_API_KEY])
def test_the_whole_history_is_read_when_a_provider_may_be_asked(repo, env, monkeypatch, name):  # noqa: F811
    """Matching a provider's usage to a Receipt looks for others it could belong to."""
    records = _history(repo)
    polled: list = []
    monkeypatch.setattr(client, "_poll_usage", lambda root, link, entries, *a: polled.append(len(entries)))
    _pass(repo, {**env, name: "1"}, records[3]["receipt_id"])
    assert polled == [len(records) + 1]
