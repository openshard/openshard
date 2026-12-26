"""Sync sends the install seal beside the receipt (seal v2, docs/receipt-seal-v2.md).

The seal must name the exact receipt that went on the wire, validate against
the vendored strict Platform schema, verify with the key it carries, and
never cost a Receipt its sync: an unsealed record goes unsigned, and a
Platform that refuses the seal still gets the receipt.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Callable
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import pytest

from openshard.history import jsonl_store, store
from openshard.history import receipt_keys as rk
from openshard.history import receipt_seal_v2 as v2
from openshard.history import receipt_signing as rs
from openshard.history.shard_hash import compute_shard_hash
from openshard.sync import client, config, envelope, outbox, transport
from openshard.sync.transport import SendResult
from openshard.util import jcs
from tests.capture_fixtures import _git, _make_repo
from tests.test_platform_sync import (
    ENDPOINT,
    KEY,
    ORG,
    RECEIPT_SCHEMA,
    _entries,
    _session,
    _sid,
    _valid,
)


@pytest.fixture
def env(tmp_path: Path) -> dict:
    return {"OPENSHARD_HOME": str(tmp_path / "home"), "PATH": os.environ.get("PATH", "")}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = _make_repo(tmp_path / "widget")
    _git(root, "remote", "add", "origin", "https://github.com/openshard/widget.git")
    return root


@pytest.fixture
def link(env: dict) -> config.PlatformLink:
    return config.save_link(endpoint=ENDPOINT, organisation_id=ORG, api_key=KEY, env=env)


@pytest.fixture
def recording():
    rt = transport.RecordingPlatformTransport()
    client.configure(transport=rt, repo_config={})
    yield rt
    client.configure(transport=None, repo_config=None)


@pytest.fixture(autouse=True)
def _signing_on(monkeypatch):
    monkeypatch.delenv(rs.DISABLE_ENV, raising=False)


def _wire(doc: dict) -> dict:
    """What HttpsPlatformTransport puts on the wire, parsed back."""
    return json.loads(json.dumps(doc, separators=(",", ":"), ensure_ascii=True, default=str))


def test_sealed_receipt_goes_with_its_seal_and_key(repo, env, link, recording):
    _session(repo, _sid(1))
    report = client.flush(repo, env=env)
    assert (report.created, report.sealed, report.signing_key) == (1, 1, "registered")
    [sent] = recording.envelopes
    _valid(RECEIPT_SCHEMA, sent)
    seal = sent["seal"]
    assert set(seal) == {"envelope", "public_key"}
    keyid, raw = rk.parse_public_key(seal["public_key"]) or (None, b"")
    assert keyid == seal["envelope"]["signatures"][0]["keyid"] == rk.read_public_key()[0]  # type: ignore[index]
    assert recording.registered_keys == [seal["public_key"]]
    digest = jcs.sha256_hex(_wire(sent)["receipt"])
    check = rs.verify_envelope(seal["envelope"], public_keys={keyid: raw}, trusted_keyids={keyid},
                               receipt_id=sent["receipt"]["receipt_id"], sync_sha256=digest)
    assert check.verdict == rs.VERDICT_VERIFIED
    statement = json.loads(base64.b64decode(seal["envelope"]["payload"]))
    assert statement["predicate"]["seal_reason"] == v2.SEAL_SYNCED
    # Digests and ids only: none of the receipt's text travels in the seal.
    assert sent["receipt"]["task_short"] and sent["receipt"]["task_short"] not in json.dumps(statement)
    assert "salt" not in json.dumps(seal)


def test_receipt_is_identical_with_or_without_a_seal(repo, env, link, recording, monkeypatch):
    _session(repo, _sid(1))
    [entry] = _entries(repo)
    client.flush(repo, env=env)
    [sent] = recording.envelopes
    built = envelope.build_envelope(_entries_coerced(repo)[0], 0, core_version=sent["source"]["version"])
    assert sent["receipt"] == _wire(built)["receipt"] and set(sent) - set(built) == {"seal"}
    assert entry == _entries(repo)[0], "sealing for sync never touches runs.jsonl"


def _entries_coerced(repo: Path) -> list[dict]:
    from openshard.history.store import load_history

    return load_history(repo / ".openshard" / "runs.jsonl", coerce=True)


def test_signing_off_sends_the_receipt_unsigned_and_registers_nothing(repo, env, link, recording, monkeypatch):
    monkeypatch.setenv(rs.DISABLE_ENV, "off")
    _session(repo, _sid(1))
    report = client.flush(repo, env=env)
    assert (report.created, report.sealed, report.signing_key) == (1, 0, None)
    assert "seal" not in recording.envelopes[0] and recording.registered_keys == []


def test_a_platform_that_refuses_the_seal_still_gets_the_receipt(repo, env, link):
    old_platform = SendResult(transport.KIND_REJECTED, 400, "invalid_payload", [{"path": "seal", "message": "unknown key"}])
    rt = transport.RecordingPlatformTransport([old_platform, SendResult(transport.KIND_CREATED, 201)])
    _session(repo, _sid(1))
    report = client.flush(repo, env=env, transport=rt)
    assert (report.created, report.rejected, report.sealed) == (1, 0, 0)
    first, second = rt.envelopes
    assert "seal" in first and "seal" not in second and first["receipt"] == second["receipt"]
    assert {r["state"] for r in outbox.load_outbox(repo).values()} == {"synced"}


def test_a_rejection_of_the_receipt_itself_is_not_resent(repo, env, link):
    privacy = SendResult(transport.KIND_REJECTED, 422, "privacy_violation", {"violations": []})
    other = SendResult(transport.KIND_REJECTED, 400, "invalid_payload", [{"path": "receipt.files", "message": "x"}])
    for result in (privacy, other):
        rt = transport.RecordingPlatformTransport([result])
        _session(repo, _sid(len(_entries(repo)) + 1))
        report = client.flush(repo, env=env, transport=rt)
        assert report.rejected == 1 and len(rt.envelopes) == 1 and "seal" in rt.envelopes[0]


def test_key_registration_without_a_route_never_blocks_sync(repo, env, link):
    rt = transport.RecordingPlatformTransport()
    rt.key_result = SendResult(transport.KIND_UNSUPPORTED, 404)
    _session(repo, _sid(1))
    report = client.flush(repo, env=env, transport=rt)
    assert (report.created, report.sealed, report.signing_key) == (1, 1, "unsupported")


def test_https_transport_registers_the_key_beside_the_receipts_route(link, monkeypatch):
    sent: list[tuple[str, dict]] = []
    https = transport.HttpsPlatformTransport(link, user_agent="openshard/test")
    monkeypatch.setattr(https, "_post", lambda url, body, classify: sent.append((url, body)) or SendResult("created", 201))
    record = {"algorithm": "ed25519", "keyid": "ed25519:" + "a" * 64, "public_key": "A" * 43 + "="}
    https.register_signing_key(record)
    assert sent == [(f"{ENDPOINT}/v1/orgs/{ORG}/signing-keys", record)]
    assert KEY not in json.dumps(sent)


# ---------------------------------------------------------------------------
# A backlog: the seal lookup reads one record, and answers as the whole-history read did
# ---------------------------------------------------------------------------


def _runs(repo: Path) -> Path:
    return repo / ".openshard" / "runs.jsonl"


def _load_history_lookup(runs_path: Path, receipt_id: str, *, sure: bool = False):
    """The lookup ``_seal_for_sync`` made before: parse all of the history."""
    return rs._find(store.load_history(runs_path, coerce=False), receipt_id)


def _backlog(repo: Path, count: int) -> list[dict]:
    for n in range(1, count + 1):
        _session(repo, _sid(n))
    return _entries(repo)


def test_a_backlog_is_sealed_without_reading_the_whole_history_per_receipt(repo, env, link, recording, monkeypatch):
    _backlog(repo, 5)
    whole_reads = []
    real = store.load_history
    monkeypatch.setattr(store, "load_history", lambda *a, **kw: whole_reads.append(a) or real(*a, **kw))
    report = client.flush(repo, env=env)
    assert (report.created, report.sealed) == (5, 5)
    assert whole_reads == []  # the client's own reads go through its imported name
    lines = rs.read_sidecar(repo / ".openshard")
    for sent in recording.envelopes:
        chain = rs.seals_for(lines, sent["receipt"]["receipt_id"])
        assert chain[-1] == sent["seal"]["envelope"] and len(chain) == 2 and rs.chain_problems(chain) == []


def _restamped(entry: dict, **changes) -> dict:
    out = {k: v for k, v in {**entry, **changes}.items() if v is not None}
    out["content_hash"] = compute_shard_hash(out)
    return out


def _line(entry: dict) -> bytes:
    return json.dumps(entry).encode()


def _escaped_id(entry: dict) -> bytes:
    return _line(entry).replace(b'"rcpt_', b'"\\u0072cpt_')


def _escaped_last_digit(entry: dict) -> bytes:
    rid = entry["receipt_id"]
    return _line(entry).replace(rid.encode(), f"{rid[:-1]}\\u00{ord(rid[-1]):02X}".encode())


# A newer copy of a record, written so that the key search cannot see it (or cannot see it as load_history does).
HIDDEN: dict[str, Callable[[dict, dict], bytes]] = {
    "carriage_return": lambda new, c: _line(c) + b"\r" + _line(new),
    "form_feed": lambda new, c: _line(c) + b"\x0c" + _line(new),
    "line_separator": lambda new, c: _line(c) + "\u2028".encode() + _line(new),
    "next_line": lambda new, c: _line(new) + "\u0085".encode() + _line(c),
    "no_break_space": lambda new, c: _line(c) + b"\n\xc2\xa0" + _line(new),
    "unit_separator": lambda new, c: _line(c) + b"\n" + _line(new) + b"\x1f",
    "inside_a_line_of_another_record": lambda new, c: b'{"parent":\r' + _line(new) + b"\r}\n" + _line(c),
    "escaped_id": lambda new, c: _escaped_id(new) + b"\n" + _line(c),
    "escaped_last_digit": lambda new, c: _line(c) + b"\n" + _escaped_last_digit(new),
}


# Each builds the file from three stored records; the second is the one looked up.
AWKWARD: dict[str, Callable[[dict, dict, dict], bytes]] = {
    "plain": lambda a, b, c: b"\n".join(map(_line, (a, b, c))) + b"\n",
    "crlf": lambda a, b, c: b"\r\n".join(map(_line, (a, b, c))),
    "bare_cr": lambda a, b, c: b"\r".join(map(_line, (a, b, c))) + b"\n",
    "malformed_and_blank": lambda a, b, c: b"\n".join([b"", b"{bad " + _line(b), _line(a), _line(b), b"  ", _line(b)[:-9], b"[1]", _line(c)]),
    "same_record_twice": lambda a, b, c: b"\n".join(map(_line, (b, a, b, c))),
    "older_copy_first": lambda a, b, c: b"\n".join(map(_line, (_restamped(b, task="old"), a, b, c))),
    "newer_copy_last": lambda a, b, c: b"\n".join(map(_line, (a, b, c, _restamped(b, task="new")))),
    "newer_copy_split_by_a_line_separator": lambda a, b, c: b"\n".join(
        [_line(a), _line(b), _line(c), json.dumps(_restamped(b, task="x\u2028y"), ensure_ascii=False).encode()]),
    "id_named_by_another_record": lambda a, b, c: b"\n".join(map(_line, (a, b, _restamped(c, parent=b["receipt_id"])))),
    "id_spelled_with_an_escape": lambda a, b, c: b"\n".join([_line(a), _escaped_id(b), _line(c)]),
    "changed_without_its_hash": lambda a, b, c: b"\n".join(map(_line, (a, {**b, "task": "edited"}, c))),
    "newer_copy_after_a_byte_order_mark": lambda a, b, c: b"\n".join([_line(a), _line(b), b"\xef\xbb\xbf" + _line({**b, "task": "edited"})]),
    "newer_copy_cut_short": lambda a, b, c: b"\n".join([_line(a), _line(b), _line(c), _line(_restamped(b, task="new"))[:-9]]),
    "older_copy_edited": lambda a, b, c: b"\n".join(map(_line, ({**b, "task": "edited"}, a, b, c))),
    "undecodable_line_after": lambda a, b, c: b"\n".join([_line(a), _line(b), b"\xff", _line(c)]),
    "undecodable_line_before": lambda a, b, c: b"\n".join([_line(a), b"\xff", _line(b), _line(c)]),
    "gone": lambda a, b, c: b"\n".join(map(_line, (a, c))),
    "empty": lambda a, b, c: b"",
    **{f"newer_copy_hidden_by_{name}": lambda a, b, c, hide=hide: b"\n".join([_line(a), _line(b), hide(_restamped(b, task="new"), c)])
       for name, hide in HIDDEN.items()},
    # Same content_hash as the older copy, but edited: the older one must not be sealed in its place.
    **{f"edited_copy_hidden_by_{name}": lambda a, b, c, hide=hide: b"\n".join([_line(a), _line(b), hide({**b, "task": "edited"}, c)])
       for name, hide in HIDDEN.items()},
}


def _expected(case: str) -> str:
    if case.startswith("newer_copy_hidden_by_") or case == "newer_copy_last":
        return "record_changed_since_discovery"
    if case.startswith("edited_copy_hidden_by_") or case == "changed_without_its_hash":
        return "content_hash_mismatch"
    if case.startswith("undecodable_line_"):
        return "seal_failed:UnicodeDecodeError"
    return "record_not_found" if case in ("gone", "empty") else v2.SEAL_SYNCED


@pytest.mark.parametrize("shard_id", [True, False], ids=["shard_id", "no_shard_id"])
@pytest.mark.parametrize("case", AWKWARD)
def test_sealing_for_sync_answers_as_the_whole_history_read_did(repo, monkeypatch, case, shard_id):
    a, b, c = _backlog(repo, 3)
    if not shard_id:
        b = _restamped(b, shard_id=None)
    history = repo / ".openshard"
    _runs(repo).write_bytes(AWKWARD[case](a, b, c))
    sidecar = rs.sidecar_path(history).read_bytes()
    monkeypatch.setattr(v2, "new_salt", lambda: "salt")  # so the field commitments are comparable too

    def attempt():
        rs.sidecar_path(history).write_bytes(sidecar)
        outcome = rs.seal_for_sync(history, b["receipt_id"], record_hash=b["content_hash"], sync_sha256="1" * 64)
        body = rs.envelope_payload(outcome.envelope) if outcome.envelope else None
        return outcome.status, outcome.reason, body and body[1]["subject"], len(rs.read_sidecar(history))

    keyed = attempt()
    with monkeypatch.context() as patched:
        patched.setattr(rs, "_find_stored", _load_history_lookup)
        assert keyed == attempt()
    assert keyed[1] == _expected(case)


@pytest.mark.parametrize("block", [64, 1 << 20])
def test_what_openshard_writes_never_needs_the_whole_read(repo, monkeypatch, block):
    a, b, c = _backlog(repo, 3)
    # Text that only looks like a hidden record: non-ASCII, separators and escapes, as json.dumps writes them.
    c = _restamped(c, task="caf\u00e9 \u2028 \r \x0c \x7f <\\u003c> " + b["receipt_id"], parent=b["receipt_id"])
    _runs(repo).write_bytes(b"\r\n".join(map(_line, (a, b, c))) + b" " * 2000 + b"\n")
    monkeypatch.setattr(jsonl_store, "_SCAN_BLOCK_BYTES", block)
    monkeypatch.setattr(store, "load_history", lambda *a, **kw: pytest.fail("read the whole history"))
    for entry in (a, b, c):
        assert rs.seal_for_sync(repo / ".openshard", entry["receipt_id"], record_hash=entry["content_hash"],
                                sync_sha256="1" * 64).reason == v2.SEAL_SYNCED


def test_an_unreadable_history_is_not_recorded_as_a_signing_failure(repo):
    [entry] = _backlog(repo, 1)
    _runs(repo).unlink()
    _runs(repo).mkdir()  # opening it fails for every user, root included
    outcome = rs.seal_for_sync(repo / ".openshard", entry["receipt_id"], record_hash=entry["content_hash"],
                               sync_sha256="1" * 64)
    assert (outcome.status, outcome.reason) == ("skipped", "record_not_found")
    assert not (Path(os.environ["OPENSHARD_HOME"]) / rs.FAILURES_FILENAME).exists()


def test_a_busy_history_is_read_without_its_lock_and_a_busy_sidecar_defers(repo, monkeypatch):
    [entry] = _backlog(repo, 1)
    history, real = repo / ".openshard", jsonl_store.history_file_lock
    busy = {_runs(repo)}

    @contextmanager
    def lock(path, *, timeout=None):
        if Path(path) in busy:
            raise jsonl_store.LockTimeoutError("busy")
        with real(path, timeout=timeout):
            yield

    monkeypatch.setattr(jsonl_store, "history_file_lock", lock)
    ask = partial(rs.seal_for_sync, history, entry["receipt_id"], record_hash=entry["content_hash"], sync_sha256="1" * 64)
    assert ask().reason == v2.SEAL_SYNCED
    busy.add(rs.sidecar_path(history))
    assert ask().reason == "sidecar_lock_timeout"


def test_a_receipt_changed_by_another_process_mid_flush_waits_for_the_next_one(repo, env, link):
    second, first = _backlog(repo, 2)  # the newest goes out first
    changed = _restamped(second, task="changed while the first was being sent")

    class ChangesHistory(transport.RecordingPlatformTransport):
        def send(self, doc):
            if not self.envelopes:  # discovery has read the old record; its seal is not made yet
                _runs(repo).write_text(json.dumps(changed) + "\n" + json.dumps(first) + "\n")
            return super().send(doc)

    rt = ChangesHistory()
    report = client.flush(repo, env=env, transport=rt)
    assert (report.created, report.pending) == (1, 1)
    assert list(outbox.load_outbox(repo)) == [first["receipt_id"]]
    assert client.flush(repo, env=env, transport=rt).created == 1
    assert [e["receipt"]["receipt_id"] for e in rt.envelopes] == [first["receipt_id"], second["receipt_id"]]
