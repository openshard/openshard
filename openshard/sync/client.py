"""Discover unsynced receipts and send them, safely, as often as you like.

``flush(root)`` is idempotent and retry-safe by construction:

* Pending work is derived from ``runs.jsonl`` against the outbox, never
  queued, so nothing can be lost or duplicated by a crash mid-flush.
* The Platform keys on ``receipt_id`` and answers ``duplicate`` for a
  replay, so sending the same receipt twice is harmless.
* A conflict or rejection is recorded once and never retried; an
  unreachable Platform stops the flush and starts an exponential backoff;
  one item the Platform fails on (500) waits by itself (``sync/held.py``);
  an invalid key pauses the link until ``openshard sync connect`` runs again.
* An open agent session is left alone until it ends or goes quiet
  (``envelope.eligibility``).
* A hosted Receipt is never resent. Verification evidence recorded after it
  synced (``openshard verify``, ``openshard verify --ci``) is sent on its own
  route, once per distinct evidence set, and only for a Receipt whose hosted
  copy is still the local one (``sync/evidence.py``).

Callers: ``openshard sync now`` (one repository, foreground), the capture
service's timer (every known repository, background), and tests through
``configure(transport=...)``. Nothing here is on an agent's hook path.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openshard.history.locate import HISTORY_RELPATH
from openshard.history.receipt_identity import stored_receipt_id
from openshard.history.seal_batch import batch_for
from openshard.history.shard_hash import stored_shard_hash
from openshard.history.store import PassRecords, load_history
from openshard.history.worktree_keep import deleted_worktrees, keep_worktrees
from openshard.sync import outbox as _outbox
from openshard.sync import seal as _seal
from openshard.sync import transport as _transport
from openshard.sync.account_limits import send_when_due
from openshard.sync.config import PlatformLink, sync_disabled
from openshard.sync.config import (
    resolve_sync_link as resolve_link,  # sync alone may use the key-less Replicas link
)
from openshard.sync.envelope import (
    OPTIONAL_RECEIPT_KEYS,
    QUIESCENT_SECONDS,
    REASON_SESSION_IN_PROGRESS,
    REASON_SESSION_QUIESCENT,
    Eligibility,
    build_envelope,
    eligibility,
    payload_hash,
    rejected_optional_key,
    without_rejected,
)
from openshard.sync.held import ServerErrors
from openshard.sync.known_records import KnownRecords, OneReceipt
from openshard.sync.quiet import QuietRepos, may_ask_provider, quiet_mark
from openshard.util.trouble import note_trouble
from openshard.verification.settle import run_due_all

DEFAULT_FLUSH_LIMIT = 50
SYNC_INTERVAL_SECONDS = 300.0

_lock = threading.Lock()
_transport_override: _transport.PlatformTransport | None = None
_repo_config_override: dict | None = None


def configure(*, transport: _transport.PlatformTransport | None = None, repo_config: dict | None = None) -> None:
    """Inject a transport / repository config for this process (tests, embedding)."""
    global _transport_override, _repo_config_override
    with _lock:
        _transport_override = transport
        _repo_config_override = repo_config


def _resend_without_unknown_blocks(sender, envelope: dict, result):
    """A Platform that predates an optional block (subagents, ran_on, agent_app) rejects the
    key; the receipt must not be lost, so it goes again without it (kept locally)."""
    for _ in OPTIONAL_RECEIPT_KEYS:
        key = rejected_optional_key(result, envelope["receipt"])
        if key is None:
            break
        without_rejected(envelope["receipt"], key)
        result = sender.send(envelope)
    return result


def _advanced_osn_enabled() -> bool:
    """Whether this organisation's ``advanced_osn`` capability is on (one cached read; never assumed)."""
    try:
        from openshard.sync.capabilities import CAPABILITY_ADVANCED_OSN, LazyCapabilities

        return bool(LazyCapabilities().enabled(CAPABILITY_ADVANCED_OSN))
    except Exception:
        return False


def _version() -> str:
    try:
        from openshard import __version__

        return str(__version__)
    except Exception:
        return "unknown"


def _repo_config(root: Path) -> dict | None:
    if _repo_config_override is not None:
        return _repo_config_override
    try:
        from openshard.config.settings import load_config_safe

        config, _valid, _path = load_config_safe(cwd=root)
        return config if isinstance(config, dict) else None
    except Exception:
        return None


@dataclass(frozen=True)
class Candidate:
    receipt_id: str
    index: int
    entry: dict
    reason: str


@dataclass
class Discovery:
    """What one look at ``runs.jsonl`` found, for one link."""

    scanned: int = 0
    without_receipt_id: int = 0
    in_progress: int = 0
    synced: int = 0
    stale: int = 0
    conflict: int = 0
    rejected: int = 0
    candidates: list[Candidate] = field(default_factory=list)
    newly_stale: list[str] = field(default_factory=list)

    @property
    def pending(self) -> int:
        return len(self.candidates)


# What an earlier load of the same history left for the next one.
_Reuse = dict[bytes, dict] | KnownRecords | OneReceipt | None


def _load(root: Path, reuse: _Reuse) -> list[dict]:
    path = root / HISTORY_RELPATH
    if isinstance(reuse, KnownRecords | OneReceipt):
        return reuse.load(path)
    return load_history(path, coerce=True, reuse=reuse)


def _first_reuse(receipt_ids: frozenset[str] | None, env: dict | os._Environ) -> _Reuse:
    """For a caller that keeps nothing. One named Receipt is read alone, unless asking a provider may compare it with others."""
    if receipt_ids is not None and len(receipt_ids) == 1 and not may_ask_provider(env):
        return OneReceipt(*receipt_ids)
    return PassRecords()


def discover(
    root: Path,
    *,
    link: PlatformLink,
    now: datetime | None = None,
    records: dict[str, dict] | None = None,
    reuse: _Reuse = None,
) -> Discovery:
    """Compare the canonical history with the outbox for *link*. Read-only.

    A record synced to this link whose ``content_hash`` has since changed
    is reported in ``newly_stale`` (the caller decides whether to persist
    that). A record synced to another link is a candidate for this one.
    *reuse* is ``load_history``'s, for a caller that loads the history again.
    """
    root = Path(root)
    found = Discovery()
    entries = _load(root, reuse)
    state = records if records is not None else _outbox.load_outbox(root)
    current = now if now is not None else datetime.now(UTC)
    for index, entry in enumerate(entries):
        found.scanned += 1
        rid = stored_receipt_id(entry)
        if rid is None:
            found.without_receipt_id += 1
            continue
        existing = state.get(rid)
        if existing is not None and _outbox.matches_link(
            existing, endpoint=link.endpoint, organisation_id=link.organisation_id
        ):
            st = existing.get("state")
            if st == _outbox.STATE_CONFLICT:
                found.conflict += 1
                continue
            if st == _outbox.STATE_REJECTED and _outbox.rejection_is_final(existing):
                found.rejected += 1
                continue
            if st == _outbox.STATE_STALE:
                found.stale += 1
                continue
            if st == _outbox.STATE_SYNCED:
                synced_hash = existing.get("record_hash")
                current_hash = stored_shard_hash(entry)
                if isinstance(synced_hash, str) and current_hash is not None and current_hash != synced_hash:
                    found.stale += 1
                    found.newly_stale.append(rid)
                else:
                    found.synced += 1
                continue
        verdict = eligibility(entry, now=current)
        if verdict.reason == REASON_SESSION_QUIESCENT and _capture_buffer_open(root, entry):
            # Quiet on disk, but capture has not closed the session yet (its
            # staging buffer may hold newer events, and the idle sweep has not
            # stamped ``session_end_not_observed``): sending now would ship a
            # copy that changes locally right after.
            verdict = Eligibility(False, REASON_SESSION_IN_PROGRESS)
        if not verdict.eligible:
            if verdict.reason == REASON_SESSION_IN_PROGRESS:
                found.in_progress += 1
            continue
        found.candidates.append(Candidate(rid, index, entry, verdict.reason))
    return found


def _capture_buffer_open(root: Path, entry: dict) -> bool:
    """True while the capture staging buffer of *entry*'s hook session still holds *entry*.

    A buffer that names another Receipt is the session's next turn: the turn
    *entry* records already closed (a hosted runtime's Stop), so it is final.
    """
    try:
        from openshard.adapters.claude_hooks import _read_buffer, buffer_path

        capture = entry.get("capture")
        if not isinstance(capture, dict) or capture.get("session_end_observed") is True:
            return False
        if capture.get("status") == "reconstructed":
            return False  # a transcript reconstruction is never held by a capture buffer
        sid, agent = capture.get("session_id"), capture.get("agent")
        if not isinstance(sid, str) or not isinstance(agent, str):
            return False
        path = buffer_path(root, sid, agent)
        if not path.is_file():
            return False
        held = ((_read_buffer(path) or {}).get("record") or {}).get("receipt_id")
        return not (isinstance(held, str) and held != stored_receipt_id(entry))
    except Exception:
        return False


def _close_idle_sessions(root: Path, now: datetime | None) -> None:
    """Let capture close sessions idle past the sync threshold before choosing what to send.

    An agent with no session-end hook (Antigravity) is otherwise only swept
    when its next session starts in this repository -- after its Receipt was
    already sent without ``session_end_not_observed``.
    """
    try:
        from openshard.adapters.claude_hooks import sweep_stale_buffers

        sweep_stale_buffers(root, max_age_seconds=QUIESCENT_SECONDS, now=now)
    except Exception as exc:
        note_trouble("capture", exc)


_MAX_REPORTED_UNBUILDABLE = 20


@dataclass
class FlushReport:
    """What one ``flush`` did. ``stopped`` names why it ended early, if it did."""

    connected: bool = False
    scanned: int = 0
    pending: int = 0
    sent: int = 0
    created: int = 0
    duplicate: int = 0
    conflict: int = 0
    rejected: int = 0
    stale: int = 0
    in_progress: int = 0
    without_receipt_id: int = 0
    stopped: str | None = None
    # Later verification evidence for Receipts that are already hosted.
    evidence_sent: int = 0
    evidence_recorded: int = 0
    evidence_not_accepted: int = 0
    evidence_unsupported: bool = False
    usage_pending: int = 0
    usage_sent: int = 0
    usage_recorded: int = 0
    usage_not_accepted: int = 0
    usage_unsupported: bool = False
    # Records this Core could not turn into an envelope. They stay pending (no
    # outbox state), so a fixed Core sends them; the flush moves on to the rest.
    unbuildable: int = 0
    unbuildable_receipts: list[dict[str, str]] = field(default_factory=list)
    # Seal v2: Receipts sent with the install's seal, and what registering its key answered.
    sealed: int = 0
    signing_key: str | None = None

    def note_unbuildable(self, receipt_id: str | None, exc: BaseException) -> None:
        self.unbuildable += 1
        if len(self.unbuildable_receipts) < _MAX_REPORTED_UNBUILDABLE:
            self.unbuildable_receipts.append({"receipt_id": receipt_id or "", "error": type(exc).__name__})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _persist_stale(root: Path, found: Discovery, records: dict[str, dict], link: PlatformLink) -> None:
    for rid in found.newly_stale:
        try:
            _outbox.put(root, _outbox.make_record(
                rid, _outbox.STATE_STALE,
                endpoint=link.endpoint, organisation_id=link.organisation_id, previous=records.get(rid),
            ))
        except Exception as exc:
            note_trouble("upload", exc)


def _not_waiting(candidates: list[Candidate], errors: ServerErrors) -> list[Candidate]:
    return [c for c in candidates if not errors.waiting(c.receipt_id)]


def _record_refusal(
    root: Path, link: PlatformLink, receipt_id: str, result: _transport.SendResult, report: FlushReport,
    previous: dict | None,
) -> None:
    """The Platform's final no: its content conflicts, or it is not acceptable. Recorded once."""
    conflict = result.kind == _transport.KIND_CONFLICT
    if conflict:
        report.conflict += 1
    else:
        report.rejected += 1
    report.pending -= 1
    _outbox.put(root, _outbox.make_record(
        receipt_id, _outbox.STATE_CONFLICT if conflict else _outbox.STATE_REJECTED,
        endpoint=link.endpoint, organisation_id=link.organisation_id,
        status=result.status, code=result.code, details=result.details, previous=previous,
    ))


def _stop_unavailable(
    report: FlushReport, env: dict | os._Environ, stamp: float | None, *, offline: bool = False,
) -> None:
    _transport.record_failure(env, now=stamp, offline=offline)
    report.stopped = "paused: unavailable"


def flush(
    root: Path,
    *,
    env: dict | os._Environ | None = None,
    link: PlatformLink | None = None,
    transport: _transport.PlatformTransport | None = None,
    now: datetime | None = None,
    limit: int = DEFAULT_FLUSH_LIMIT,
    receipt_ids: frozenset[str] | None = None,
    reuse: _Reuse = None,
) -> FlushReport:
    """Send every eligible unsynced receipt in *root* to the Platform. Never raises.

    *reuse* is ``load_history``'s, for a caller that flushes the same history once per session.
    Without it, a pass for one Receipt reads only that Receipt, so its report counts no others.
    """
    env = os.environ if env is None else env
    root = Path(root)
    report = FlushReport()
    try:
        link = link or resolve_link(env)
        if link is None:
            report.stopped = "not_connected"
            return report
        report.connected = True
        disabled = sync_disabled(env, _repo_config(root))
        if disabled is not None:
            report.stopped = disabled
            return report
        paused = _transport.paused(env, link, now=now.timestamp() if now is not None else None)
        if paused is not None:
            report.stopped = f"paused: {paused}"
            return report

        _close_idle_sessions(root, now)
        records = _outbox.load_outbox(root)
        # Each step still looks at the file, so it sees changes made while sending; only lines
        # unchanged since the last load skip parsing. Their records are shared: never mutate one.
        reuse = _first_reuse(receipt_ids, env) if reuse is None else reuse
        found = discover(root, link=link, now=now, records=records, reuse=reuse)
        if receipt_ids is not None:
            found.candidates = [c for c in found.candidates if c.receipt_id in receipt_ids]
            found.newly_stale = [rid for rid in found.newly_stale if rid in receipt_ids]
        else:
            # Newest first, so a Receipt made while a backlog goes out does not wait behind it.
            # A caller that names Receipts gets them in the order they were made.
            found.candidates.reverse()
        _persist_stale(root, found, records, link)
        report.scanned = found.scanned
        report.pending = found.pending
        report.stale = found.stale
        report.in_progress = found.in_progress
        report.without_receipt_id = found.without_receipt_id

        sender = transport or _transport_override or _transport.HttpsPlatformTransport(
            link, user_agent=f"openshard/{_version()}"
        )
        version = _version()
        stamp = now.timestamp() if now is not None else None
        advanced_osn = _advanced_osn_enabled()
        errors = ServerErrors(link, "receipt", stamp)
        sending = _not_waiting(found.candidates, errors)[: max(0, int(limit))]
        batch = batch_for(root / HISTORY_RELPATH.parent, len(sending))
        for candidate in sending:
            try:
                envelope = build_envelope(candidate.entry, candidate.index, core_version=version,
                                          multi_agent=advanced_osn)
            except Exception as exc:  # one malformed record must not block every later Receipt
                report.note_unbuildable(candidate.receipt_id, exc)
                continue
            decision = _seal.seal_for(root, candidate.receipt_id, stored_shard_hash(candidate.entry), envelope["receipt"],
                                      batch=batch)
            if decision.status == _seal.DEFERRED:
                continue  # it changed since discovery (or the sidecar was busy): the next flush sends it
            if decision.seal is not None:
                envelope["seal"] = decision.seal
                report.sealed += 1
                if report.signing_key is None:
                    report.signing_key = _seal.register_key(sender, decision.seal)
            result = sender.send(envelope)
            if "seal" in envelope and _seal.rejected_for_seal(result):
                # A Platform that predates seal v2 rejects the unknown key; the
                # receipt itself is what must not be lost, so send it unsigned.
                envelope.pop("seal")
                report.sealed -= 1
                result = sender.send(envelope)
            result = _resend_without_unknown_blocks(sender, envelope, result)
            report.sent += 1
            previous = records.get(candidate.receipt_id)
            if result.accepted:
                errors.answered(candidate.receipt_id)
                _transport.clear_backoff(env)
                if result.kind == _transport.KIND_CREATED:
                    report.created += 1
                else:
                    report.duplicate += 1
                _outbox.put(root, _outbox.make_record(
                    candidate.receipt_id, _outbox.STATE_SYNCED,
                    endpoint=link.endpoint, organisation_id=link.organisation_id,
                    payload_hash=payload_hash(envelope["receipt"]),
                    record_hash=stored_shard_hash(candidate.entry),
                    previous=previous,
                ))
                report.pending -= 1
            elif result.kind in (_transport.KIND_CONFLICT, _transport.KIND_REJECTED):
                errors.answered(candidate.receipt_id)
                _record_refusal(root, link, candidate.receipt_id, result, report, previous)
            elif result.kind in _transport.LINK_KINDS:
                _transport.record_link_failure(result.kind, env, now=now.timestamp() if now is not None else None)
                report.stopped = f"paused: {result.kind}"
                return report
            elif not errors.carry_on(candidate.receipt_id, result):
                _stop_unavailable(report, env, stamp, offline=result.code == _transport.CODE_OFFLINE)
                return report
        if not errors.finish():
            _stop_unavailable(report, env, stamp)
            return report
        _flush_evidence(root, link, sender, report, env=env, version=version, stamp=stamp, limit=limit,
                        receipt_ids=receipt_ids, reuse=reuse)
        _flush_usage(root, link, sender, report, env=env, version=version, stamp=stamp, limit=limit,
                     receipt_ids=receipt_ids, reuse=reuse)
        return report
    except Exception as exc:
        note_trouble("upload", exc, env)
        report.stopped = report.stopped or "error"
        return report


# ``evidence_inputs`` -> ``evidence_hash`` of evidence the Platform already decided, so the
# timer's next pass over an unchanged history does not build every envelope again.
_DECIDED_EVIDENCE: dict[str, str] = {}
_MAX_DECIDED_EVIDENCE = 50_000


def _already_decided(inputs: str | None, record: dict) -> bool:
    decided = _DECIDED_EVIDENCE.get(inputs) if inputs is not None else None
    return decided is not None and decided == record.get("evidence_hash")


def _remember_decided(inputs: str | None, digest: str) -> None:
    if inputs is None:
        return
    if len(_DECIDED_EVIDENCE) >= _MAX_DECIDED_EVIDENCE:
        _DECIDED_EVIDENCE.clear()
    _DECIDED_EVIDENCE[inputs] = digest


def _flush_evidence(
    root: Path,
    link: PlatformLink,
    sender: Any,
    report: FlushReport,
    *,
    env: dict | os._Environ,
    version: str,
    stamp: float | None,
    limit: int,
    receipt_ids: frozenset[str] | None = None,
    reuse: _Reuse = None,
) -> None:
    """Send later verification evidence for Receipts whose hosted copy is the local one.

    Derived like receipts are: every flush compares what this machine would
    send now (``evidence_hash``) with what the outbox says it last decided
    with the Platform, so a new attestation is picked up and an unchanged
    one costs nothing. A Platform without the route is skipped quietly; a
    Receipt it does not hold yet is tried again next flush.
    """
    send_evidence = getattr(sender, "send_evidence", None)
    if not callable(send_evidence):
        return
    from openshard.sync.evidence import (
        build_evidence_envelope,
        drop_check_origins,
        evidence_hash,
        evidence_inputs,
    )
    from openshard.verification.post_session import AttestationIndex, load_attestations

    attestations = load_attestations(root / HISTORY_RELPATH.parent)
    if not attestations:
        return
    named = AttestationIndex(attestations)
    records = _outbox.load_outbox(root)
    entries = _load(root, reuse)
    budget = max(0, int(limit))
    errors = ServerErrors(link, "evidence", stamp)
    for index, entry in enumerate(entries):
        if budget <= 0:
            return
        rid = stored_receipt_id(entry)
        if receipt_ids is not None and rid not in receipt_ids:
            continue
        record = records.get(rid) if rid is not None else None
        if rid is None or record is None or record.get("state") != _outbox.STATE_SYNCED:
            continue
        if not _outbox.matches_link(record, endpoint=link.endpoint, organisation_id=link.organisation_id):
            continue
        synced_hash = record.get("record_hash")
        current_hash = stored_shard_hash(entry)
        if isinstance(synced_hash, str) and current_hash is not None and current_hash != synced_hash:
            continue  # changed locally since sync: the hosted Receipt is a different one
        naming = named.naming(entry)
        inputs = evidence_inputs(entry, index, naming, core_version=version)
        if _already_decided(inputs, record):
            continue
        try:
            envelope = build_evidence_envelope(entry, index, naming, core_version=version)
        except Exception as exc:  # same as receipts: skip it, keep it pending, carry on
            report.note_unbuildable(rid, exc)
            continue
        if envelope is None:
            continue
        digest = evidence_hash(envelope)
        if record.get("evidence_hash") == digest:
            _remember_decided(inputs, digest)
            continue  # already decided for exactly this evidence
        if errors.waiting(rid):
            continue
        result = send_evidence(rid, envelope)
        if result.kind == _transport.KIND_REJECTED and drop_check_origins(envelope):
            result = send_evidence(rid, envelope)  # a Platform that predates the guard label
        budget -= 1
        report.evidence_sent += 1
        if result.accepted or result.kind in (_transport.KIND_CONFLICT, _transport.KIND_REJECTED):
            errors.answered(rid)
        if result.accepted:
            _transport.clear_backoff(env)
            report.evidence_recorded += 1
            _outbox.put(root, _outbox.with_evidence(record, _outbox.STATE_SYNCED, evidence_hash=digest))
        elif result.kind in (_transport.KIND_CONFLICT, _transport.KIND_REJECTED):
            report.evidence_not_accepted += 1
            state = _outbox.STATE_CONFLICT if result.kind == _transport.KIND_CONFLICT else _outbox.STATE_REJECTED
            _outbox.put(root, _outbox.with_evidence(
                record, state, evidence_hash=digest,
                status=result.status, code=result.code, details=result.details,
            ))
        elif result.kind == _transport.KIND_RECEIPT_PENDING:
            continue
        elif result.kind == _transport.KIND_UNSUPPORTED:
            report.evidence_unsupported = True
            return
        elif result.kind in _transport.LINK_KINDS:
            _transport.record_link_failure(result.kind, env, now=stamp)
            report.stopped = f"paused: {result.kind}"
            return
        elif not errors.carry_on(rid, result):
            _stop_unavailable(report, env, stamp, offline=result.code == _transport.CODE_OFFLINE)
            return
    if not errors.finish():
        _stop_unavailable(report, env, stamp)


def _poll_usage(
    root: Path, link: PlatformLink, entries: list[dict], records: dict, report: FlushReport,
    env: dict | os._Environ, stamp: float | None, receipt_ids: frozenset[str] | None,
) -> None:
    # One bounded provider poll per flush; existing outbox stores retry cadence.
    from openshard.adapters.codex_thread_usage import poll_active_thread
    from openshard.adapters.cursor_usage import AUTO_POLL_SECONDS, auto_reconcile_usage

    current = stamp if stamp is not None else datetime.now(UTC).timestamp()
    for entry in entries:
        rid = stored_receipt_id(entry)
        record = records.get(rid) if rid is not None else None
        if (rid is None or record is None or record.get("state") != _outbox.STATE_SYNCED
                or (receipt_ids is not None and rid not in receipt_ids)
                or not _outbox.matches_link(record, endpoint=link.endpoint, organisation_id=link.organisation_id)
                or stored_shard_hash(entry) != record.get("record_hash")):
            continue
        # Keep delayed provider usage eligible for bounded background polling.
        synced_at = record.get("synced_at")
        try:
            synced = datetime.fromisoformat(str(synced_at).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if current - synced > 7 * 24 * 60 * 60:
            continue
        if record.get("cursor_usage_polling"):
            report.usage_pending += 1
        checked = record.get("codex_usage_poll_at", record.get("cursor_usage_poll_at"))
        if isinstance(checked, (int, float)) and current - checked < AUTO_POLL_SECONDS:
            continue
        if poll_active_thread(root, entries, entry, env):
            records[rid] = dict(record, codex_usage_poll_at=current)
            _outbox.put(root, records[rid])
            break
        if auto_reconcile_usage(root, entries, entry, env=env):
            record = dict(record, cursor_usage_poll_at=current, cursor_usage_polling=True)
            if not records[rid].get("cursor_usage_polling"):
                report.usage_pending += 1
            _outbox.put(root, record)
            records[rid] = record
            break


def _flush_usage(
    root: Path,
    link: PlatformLink,
    sender: Any,
    report: FlushReport,
    *,
    env: dict | os._Environ,
    version: str,
    stamp: float | None,
    limit: int,
    receipt_ids: frozenset[str] | None = None,
    reuse: _Reuse = None,
) -> None:
    """Send later usage evidence for Receipts whose hosted copy is the local one.

    Same derivation as verification evidence: compare ``usage_hash`` with the
    outbox. A Platform without the route is skipped quietly.
    """
    send_usage = getattr(sender, "send_usage", None)
    if not callable(send_usage):
        return
    from openshard.history.usage_evidence import load_usage_attestations
    from openshard.sync.usage import build_usage_envelope, usage_hash
    from openshard.verification.post_session import AttestationIndex

    records = _outbox.load_outbox(root)
    entries = _load(root, reuse)
    _poll_usage(root, link, entries, records, report, env, stamp, receipt_ids)
    attestations = load_usage_attestations(root / HISTORY_RELPATH.parent)
    if not attestations:
        return
    named = AttestationIndex(attestations)
    budget = max(0, int(limit))
    errors = ServerErrors(link, "usage", stamp)
    for entry in entries:
        if budget <= 0:
            return
        rid = stored_receipt_id(entry)
        if receipt_ids is not None and rid not in receipt_ids:
            continue
        record = records.get(rid) if rid is not None else None
        if rid is None or record is None or record.get("state") != _outbox.STATE_SYNCED:
            continue
        if not _outbox.matches_link(record, endpoint=link.endpoint, organisation_id=link.organisation_id):
            continue
        synced_hash = record.get("record_hash")
        current_hash = stored_shard_hash(entry)
        if isinstance(synced_hash, str) and current_hash is not None and current_hash != synced_hash:
            continue
        envelope = build_usage_envelope(entry, named.naming(entry), core_version=version)
        if envelope is None:
            continue
        digest = usage_hash(envelope)
        if record.get("usage_hash") == digest:
            continue
        if errors.waiting(rid):
            continue
        result = send_usage(rid, envelope)
        budget -= 1
        report.usage_sent += 1
        if result.accepted or result.kind in (_transport.KIND_CONFLICT, _transport.KIND_REJECTED):
            errors.answered(rid)
        if result.accepted:
            _transport.clear_backoff(env)
            report.usage_recorded += 1
            _outbox.put(root, _outbox.with_usage(record, _outbox.STATE_SYNCED, usage_hash=digest))
        elif result.kind in (_transport.KIND_CONFLICT, _transport.KIND_REJECTED):
            report.usage_not_accepted += 1
            state = _outbox.STATE_CONFLICT if result.kind == _transport.KIND_CONFLICT else _outbox.STATE_REJECTED
            _outbox.put(root, _outbox.with_usage(
                record, state, usage_hash=digest,
                status=result.status, code=result.code, details=result.details,
            ))
        elif result.kind == _transport.KIND_RECEIPT_PENDING:
            report.usage_pending += 1
            continue
        elif result.kind == _transport.KIND_UNSUPPORTED:
            report.usage_unsupported = True
            return
        elif result.kind in _transport.LINK_KINDS:
            _transport.record_link_failure(result.kind, env, now=stamp)
            report.stopped = f"paused: {result.kind}"
            return
        elif not errors.carry_on(rid, result):
            _stop_unavailable(report, env, stamp, offline=result.code == _transport.CODE_OFFLINE)
            return
    if not errors.finish():
        _stop_unavailable(report, env, stamp)


def status(root: Path, *, env: dict | os._Environ | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Everything ``openshard sync status`` shows for *root*. Read-only, never raises."""
    env = os.environ if env is None else env
    root = Path(root)
    try:
        link = resolve_link(env)
        doc: dict[str, Any] = {
            "connected": link is not None,
            "link": link.to_public_dict() if link else None,
            "disabled": sync_disabled(env, _repo_config(root)),
            "paused": _transport.in_backoff(env, now=now.timestamp() if now is not None else None),
            "outbox": str(_outbox.OUTBOX_RELPATH.as_posix()),
        }
        if link is None:
            return doc
        records = _outbox.load_outbox(root)
        found = discover(root, link=link, now=now, records=records)
        counts = _outbox.summarize(records, endpoint=link.endpoint, organisation_id=link.organisation_id)
        counts[_outbox.STATE_STALE] += len(found.newly_stale)
        counts[_outbox.STATE_SYNCED] = found.synced
        doc.update({
            "scanned": found.scanned,
            "pending": found.pending,
            "in_progress": found.in_progress,
            "without_receipt_id": found.without_receipt_id,
            **counts,
            "problems": [
                {"receipt_id": rid, "state": rec.get("state"), "error": rec.get("last_error")}
                for rid, rec in sorted(records.items())
                if rec.get("state") in _outbox.TERMINAL_STATES
                and _outbox.matches_link(rec, endpoint=link.endpoint, organisation_id=link.organisation_id)
            ][:20],
        })
        return doc
    except Exception:
        return {"connected": False, "link": None, "disabled": None, "paused": None, "error": "unavailable"}


def flush_if_changed(
    root: Path,
    quiet: QuietRepos,
    *,
    env: dict | os._Environ | None = None,
    transport: _transport.PlatformTransport | None = None,
    now: datetime | None = None,
) -> FlushReport:
    """``flush``, unless *root* is still exactly as its last pass left it, with nothing to do.

    For a caller that flushes the same repositories again and again. An open session is still
    closed on time: that writes to the history, which makes *root* changed.
    """
    env = os.environ if env is None else env
    link = resolve_link(env)
    stamp = now.timestamp() if now is not None else None
    if link is None or sync_disabled(env, _repo_config(root)) or _transport.paused(env, link, now=stamp):
        return flush(root, env=env, transport=transport, now=now)  # it says why it stopped
    _close_idle_sessions(root, now)
    before = quiet_mark(root, link, env, now)
    unchanged = quiet.report(root, before)
    if unchanged is not None:
        return unchanged
    report = flush(root, env=env, link=link, transport=transport, now=now, reuse=quiet.records(root))
    quiet.remember(root, before, report)
    return report


# What this process's timer found nothing to do in; ``openshard sync now`` always looks.
_QUIET_REPOS = QuietRepos()


def flush_repos(
    roots: Iterable[Path],
    *,
    env: dict | os._Environ | None = None,
    transport: _transport.PlatformTransport | None = None,
) -> list[FlushReport]:
    """``flush_if_changed`` for each repository root that still has a history file. Never raises."""
    reports: list[FlushReport] = []
    for raw in roots:
        try:
            root = Path(raw)
            if not (root / HISTORY_RELPATH).is_file():
                continue
            reports.append(flush_if_changed(root, _QUIET_REPOS, env=env, transport=transport))
        except Exception as exc:
            note_trouble("upload", exc, env)
    return reports


# Set by ``request_sync`` (a per-turn Receipt was sealed in this process) to
# end the current wait early; the loop still flushes at most once per wake.
_SYNC_REQUESTED = threading.Event()
_WAKE_POLL_SECONDS = 0.25


def request_sync() -> None:
    """Ask ``sync_periodically`` in this process to flush now instead of at its next tick."""
    _SYNC_REQUESTED.set()


def _next_tick(stop: threading.Event, interval: float) -> bool:
    """Wait for the next flush: *interval*, or sooner on ``request_sync``. False once *stop* is set."""
    deadline = time.monotonic() + interval
    while not stop.wait(max(0.0, min(_WAKE_POLL_SECONDS, deadline - time.monotonic()))):
        if _SYNC_REQUESTED.is_set():
            _SYNC_REQUESTED.clear()
            return True
        if time.monotonic() >= deadline:
            return True
    return False


# Between two passes while a backlog is going through: a pass sends at most
# ``DEFAULT_FLUSH_LIMIT`` Receipts.
BACKLOG_PAUSE_SECONDS = 10.0


def _more_to_send(reports: Iterable[FlushReport]) -> bool:
    """Whether the Platform took Receipts in this pass and more are waiting.

    A pass that stopped (backoff, sync off) or got nothing through waits for the next tick.
    """
    return any(r.stopped is None and r.pending > 0 and r.created + r.duplicate > 0 for r in reports)


def _with_deleted_worktrees(roots: Iterable[Path], env: dict | os._Environ | None) -> list[Path]:
    """*roots*, plus the kept history of each deleted worktree whose main checkout still allows sync."""
    kept = [k.root for k in deleted_worktrees(env) if sync_disabled(env, _repo_config(k.main)) is None]
    return [*roots, *kept]


def sync_periodically(
    stop: threading.Event,
    *,
    repos: Callable[[], Iterable[Path]],
    env: dict | os._Environ | None = None,
    interval: float = SYNC_INTERVAL_SECONDS,
    transport: _transport.PlatformTransport | None = None,
) -> None:
    """Long-running processes (the capture service): flush every known repository until *stop*.

    Without a link nothing is sent: ``resolve_link`` reads one small file and
    the loop goes back to waiting. A worktree's history is copied either way,
    so deleting the worktree does not lose it (history/worktree_keep.py). A
    backlog goes out a pass at a time, ``BACKLOG_PAUSE_SECONDS`` apart.
    """
    env = os.environ if env is None else env
    wait = interval
    while _next_tick(stop, wait):
        wait = interval
        keep_worktrees(repos, env)
        run_due_all(repos)  # the same timer starts settled Tasks' re-runs (verification/settle.py), linked or not
        if resolve_link(env) is None:
            continue
        try:
            if _more_to_send(flush_repos(_with_deleted_worktrees(repos(), env), env=env, transport=transport)):
                wait = min(interval, BACKLOG_PAUSE_SECONDS)
            send_when_due(env)  # does nothing unless `openshard usage limits --auto on`
        except Exception as exc:
            note_trouble("upload", exc, env)
    keep_worktrees(repos, env)
    if resolve_link(env) is not None:
        try:
            flush_repos(_with_deleted_worktrees(repos(), env), env=env, transport=transport)
        except Exception as exc:
            note_trouble("upload", exc, env)
