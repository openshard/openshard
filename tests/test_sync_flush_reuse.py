"""One flush parses an unchanged history line once, and still sees what changed while it was sending.

``flush`` reads ``runs.jsonl`` once per step (receipts, verification evidence,
usage). The steps share ``load_history``'s ``reuse`` dict, so a later read
skips parsing for byte-identical lines only: a record amended or appended
during a send must reach the later steps as it is on disk.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from openshard.history import store
from openshard.history.receipt_identity import new_receipt_id
from openshard.history.shard_hash import compute_shard_hash, stored_shard_hash
from openshard.history.store import amend_latest_record, load_history
from openshard.history.usage_evidence import record_usage_attestation
from openshard.sync import client, config, outbox
from openshard.sync.transport import RecordingPlatformTransport
from tests.capture_fixtures import _make_repo
from tests.test_cursor_usage import AGENT, RUN, _agent_body, _counts, _cursor_session, _run
from tests.test_verification_sync import ENDPOINT, KEY, ORG, RUNS, _rerun


@pytest.fixture
def env(tmp_path: Path) -> dict:
    env = {"OPENSHARD_HOME": str(tmp_path / "home"), "PATH": os.environ.get("PATH", "")}
    config.save_link(endpoint=ENDPOINT, organisation_id=ORG, api_key=KEY, env=env)
    return env


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _make_repo(tmp_path / "widget")


class _DuringSend(RecordingPlatformTransport):
    """Runs *action* while the first Receipt is being sent."""

    def __init__(self, action) -> None:
        super().__init__()
        self._action = action

    def send(self, envelope: dict):
        if not self.envelopes:
            self._action()
        return super().send(envelope)


def _record_usage(repo: Path, entry: dict) -> None:
    from openshard.adapters.cursor_usage import reconcile_agent_usage

    reconcile_agent_usage(repo, [entry], AGENT, _agent_body(_run(RUN, _counts(8, 2))))


def _session_with_later_evidence(repo: Path) -> dict:
    """An ended session that has both a verification and a usage attestation to send."""
    entry = _cursor_session(repo, ended=True)
    _rerun(repo, entry)
    _record_usage(repo, entry)
    return entry


def _append_copy(repo: Path, entry: dict) -> dict:
    record = copy.deepcopy(entry)
    record["receipt_id"] = new_receipt_id()
    record["content_hash"] = compute_shard_hash(record)
    with (repo / RUNS).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")
    return record


def test_a_record_amended_during_send_gets_no_stale_evidence_or_usage(repo, env):
    entry = _session_with_later_evidence(repo)
    before = stored_shard_hash(entry)

    def amend() -> None:
        amend_latest_record(repo / RUNS, "note", lambda rec: rec.__setitem__("note", "reviewed"))

    sender = _DuringSend(amend)
    report = client.flush(repo, env=env, transport=sender)
    assert (report.stopped, report.created) == (None, 1)
    assert stored_shard_hash(load_history(repo / RUNS)[-1]) != before
    assert (sender.evidence_envelopes, sender.usage_envelopes) == ([], [])

    # Control: without the amendment both are sent, so the assertion above means something.
    other = config.save_link(endpoint=ENDPOINT, organisation_id="11111111-2222-4333-8444-555555555555",
                             api_key=KEY, env=env)
    control = RecordingPlatformTransport()
    client.flush(repo, env=env, link=other, transport=control)
    assert (len(control.evidence_envelopes), len(control.usage_envelopes)) == (1, 1)


def test_a_record_appended_during_the_flush_is_seen_by_the_later_steps(repo, env):
    first = _session_with_later_evidence(repo)
    added: list[dict] = []

    def append() -> None:
        # A second Receipt, hosted already, with its own evidence, lands while the first is sent.
        record = _append_copy(repo, first)
        outbox.put(repo, outbox.make_record(
            record["receipt_id"], outbox.STATE_SYNCED, endpoint=ENDPOINT, organisation_id=ORG,
            record_hash=record["content_hash"],
        ))
        _rerun(repo, record)
        usage = json.loads((repo / ".openshard" / "usage.jsonl").read_text(encoding="utf-8").splitlines()[0])
        usage.update(receipt_id=record["receipt_id"], attestation_id="uat_" + "b" * 32, digest="other")
        record_usage_attestation(repo, usage)
        added.append(record)

    sender = _DuringSend(append)
    report = client.flush(repo, env=env, transport=sender)
    assert (report.stopped, report.scanned, report.created) == (None, 1, 1)
    both = [first["receipt_id"], added[0]["receipt_id"]]
    assert [e["receipt_id"] for e in sender.evidence_envelopes] == both
    assert [e["receipt_id"] for e in sender.usage_envelopes] == both


def test_the_later_loads_parse_only_changed_lines_and_never_mutate_a_record(repo, env, monkeypatch):
    _append_copy(repo, _session_with_later_evidence(repo))
    history = repo / RUNS
    # The one with evidence last, so it goes out first and the other is amended meanwhile.
    history.write_text("".join(reversed(history.read_text(encoding="utf-8").splitlines(keepends=True))), encoding="utf-8")
    parsed: list[str] = []
    loads: list[list[dict]] = []
    parse, load = store._parse_record, client.load_history

    def counting_parse(line: str):
        parsed.append(line)
        return parse(line)

    def recording_load(*args, **kwargs):
        # Only the flush's own loads: capture and signing read the file through other names.
        monkeypatch.setattr(store, "_parse_record", counting_parse)
        try:
            entries = load(*args, **kwargs)
        finally:
            monkeypatch.setattr(store, "_parse_record", parse)
        loads.append(entries)
        return entries

    monkeypatch.setattr(client, "load_history", recording_load)

    def amend() -> None:
        older, newer = history.read_text(encoding="utf-8").splitlines(keepends=True)
        record = {**json.loads(older), "note": "reviewed"}
        record["content_hash"] = compute_shard_hash(record)
        history.write_text(json.dumps(record) + "\n" + newer, encoding="utf-8")

    sender = _DuringSend(amend)
    report = client.flush(repo, env=env, transport=sender)
    assert (report.stopped, report.created) == (None, 1)  # the amended one waits for the next flush
    assert (len(sender.evidence_envelopes), len(sender.usage_envelopes)) == (1, 1)
    assert len(loads) == 3  # receipts, evidence, usage: every step still reads the file
    # Two lines at first, then the amended one; the usage step finds nothing new to parse.
    assert len(parsed) == 3 and parsed[2] == history.read_text(encoding="utf-8").splitlines()[0]
    # Shared between the steps, so each record must still be exactly what the file says.
    monkeypatch.undo()
    assert loads[2] == load_history(repo / RUNS)
    assert loads[0][1] is loads[2][1]


def test_nothing_parsed_is_kept_for_the_next_flush(repo, env, monkeypatch):
    _cursor_session(repo, ended=True)
    seen: list[dict] = []
    load = client.load_history

    def recording_load(*args, **kwargs):
        seen.append(dict(kwargs["reuse"]))
        return load(*args, **kwargs)

    monkeypatch.setattr(client, "load_history", recording_load)
    client.flush(repo, env=env, transport=RecordingPlatformTransport())
    client.flush(repo, env=env, transport=RecordingPlatformTransport())
    assert [len(held) for held in seen] == [0, 1, 0, 1]
