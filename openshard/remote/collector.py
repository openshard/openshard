"""The remote-capture collector: spool on the hook path, send off it.

Three entry points:

``record``   called by the hook fold (``adapters/claude_hooks.py``) with the
             Events a hook just produced. Appends them to the local spool
             and returns; it never touches the network. A no-op unless this
             runtime is attached to a remote capture.
``flush``    sends what the spool holds, in batches, acknowledging each only
             after the Platform accepted it; then, when a session has ended
             or a verification was recorded, delivers the Receipt and its
             verification evidence through the capture.
``notify``   asks for a flush soon without waiting for it: wakes the capture
             service's flusher thread when there is one, else starts a
             detached one-shot flusher (throttled, one at a time).

Streaming, not end-of-run upload. The runtime may be destroyed at any
moment and no provider guarantees a session-end event, so Events leave a few
seconds after they happen. The end of the session is just one more Event:
if it never arrives, the Platform says so.

Failure handling, all local to this machine:

* network / 429 / 5xx: exponential backoff (5 s doubling to 5 min); the spool
  keeps growing and drains when the Platform is back;
* 400 / 422 for a batch: the batch is resent one Event at a time and only
  the Events the Platform refuses are dropped (counted as ``rejected``), so
  one bad Event cannot hold the journal back;
* 401: the token is dead (expired or revoked): stop, keep the spool, say so;
* 409 journal full: stop sending Events.

Nothing here raises into a hook, and nothing here logs the token.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openshard.connected.config import (
    ConnectedSession,
    resolve_connection,
    session_from_entry,
)
from openshard.connected.config import sink_id as connected_sink_id
from openshard.remote import spool
from openshard.remote.config import resolve_attachment
from openshard.util.trouble import carry_on, note_trouble

if TYPE_CHECKING:
    from openshard.history.store import PassRecords

CONTRACT = "openshard.remote-capture"
CONTRACT_VERSION = "1"
SOURCE_PRODUCT = "openshard-core"

FLUSH_INTERVAL_SECONDS = 5.0  # how soon after an Event a flush is attempted, and the least time between flushers
HEARTBEAT_SECONDS = 60.0  # while a flusher is alive and idle, how often it tells the Platform so
_BACKOFF_MIN_SECONDS = 5.0
_BACKOFF_MAX_SECONDS = 300.0
_MAX_BATCHES_PER_FLUSH = 60
_FLUSH_LOCK_TIMEOUT = 0.2

STOP_UNAUTHORIZED = "unauthorized"  # the token is expired or revoked
STOP_FULL = "journal_full"
_PASSING_STOPS = ("busy", "backoff", "unavailable", "error")  # may clear by themselves, so worth trying again soon

_wake = threading.Event()
_background_active = False

# This process's last look at each session's history that found nothing to send or to wait for:
# spool folder -> (what had been asked for by then, when). Never evidence that anything was delivered.
_looked: dict[str, tuple[tuple[Any, Any], float]] = {}
# Sessions whose look has been skipped since: when the next one is due even if nothing asks.
_look_due: dict[str, float] = {}


def _version() -> str:
    try:
        from openshard import __version__

        return str(__version__)
    except Exception:
        return "unknown"


@dataclass
class RemoteFlushReport:
    attached: bool = False
    batches: int = 0
    events_sent: int = 0
    events_rejected: int = 0
    pending: int = 0
    heartbeat: bool = False
    receipts: dict[str, Any] | None = None
    stopped: str | None = None
    repos: list[str] = field(default_factory=list)
    retry_soon: bool = False  # a heartbeat was attempted and not accepted, or a session's flush hit a passing stop

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def add(self, part: RemoteFlushReport) -> None:
        """Fold one session's report into this one, the total over every session."""
        self.attached = self.attached or part.attached
        for name in ("batches", "events_sent", "events_rejected", "pending"):
            setattr(self, name, getattr(self, name) + getattr(part, name))
        self.heartbeat = self.heartbeat or part.heartbeat
        self.stopped = self.stopped or part.stopped
        # ``stopped`` keeps only the first reason; a later session's passing one must not be lost.
        self.retry_soon = self.retry_soon or part.retry_soon or part.stopped in _PASSING_STOPS
        self.repos = list(dict.fromkeys([*self.repos, *part.repos]))
        if part.receipts is not None:
            if self.receipts is None:
                self.receipts = dict(part.receipts)
            else:
                for key, value in part.receipts.items():
                    if isinstance(value, int) and not isinstance(value, bool):
                        self.receipts[key] = int(self.receipts.get(key) or 0) + value
                    elif value and not self.receipts.get(key):
                        self.receipts[key] = value


# ---------------------------------------------------------------------------
# Hook path: spool only
# ---------------------------------------------------------------------------


def record(
    repo_root: Path,
    events: list[dict],
    *,
    record: dict | None = None,
    entry: dict | None = None,
    finalized: bool = False,
    env: dict | os._Environ | None = None,
) -> int:
    """Spool the Events a hook just produced. Returns how many were spooled (0 when not attached). Never raises.

    *record* is the session's identity (``receipt_id`` / ``shard_id`` /
    ``run_id``) once minted; *entry* the folded record when this hook
    folded one, whose git-observed file Events are spooled once each;
    *finalized* that the session's Receipt is now complete and should be
    delivered.
    """
    try:
        attachment = resolve_attachment(env)
        connection = None
        connected = None
        if attachment is not None:
            capture_id = attachment.capture_id
        else:
            connection = resolve_connection(env)
            connected = session_from_entry(entry, record, env=env)
            if connection is None or connected is None:
                return 0
            capture_id = connected_sink_id(connection, connected)
        file_events: list[dict] = []
        if isinstance(entry, dict):
            file_events = [
                e for e in (entry.get("events") or [])
                if isinstance(e, dict) and e.get("event_type") == "file.changed"
            ]
        env = spool.session_env(env, capture_id)
        count = spool.append(
            env, capture_id, [e for e in events if isinstance(e, dict)],
            link=record if isinstance(record, dict) else None, repo_root=repo_root, file_events=file_events,
        )
        if count or isinstance(entry, dict):
            spool.update_state(env, capture_id, activity_at=time.time())
        if connected is not None:
            spool.update_state(env, capture_id, connected=connected.to_state())
        # Keep asking until the existing sync eligibility gate seals the Receipt.
        # Providers without SessionEnd still need the ordinary idle sweep/upload.
        if finalized or isinstance(entry, dict) or (isinstance(record, dict) and record.get("receipt_id")):
            asked = {"deliver_asked": secrets.token_hex(8)} if finalized else {}
            spool.update_state(env, capture_id, deliver=True, **asked)
        if count or finalized:
            notify(env)
        return count
    except Exception as exc:
        note_trouble("cloud_capture", exc, env)
        return 0


def request_delivery(env: dict | os._Environ | None = None, *, repo_root: Path | None = None) -> bool:
    """Ask the next flush to deliver Receipts and verification evidence (after ``openshard verify``). Never raises."""
    try:
        attachment = resolve_attachment(env)
        source = os.environ if env is None else env
        if attachment is None and spool._SCOPE_ENV not in source:
            candidates = spool.connected_envs(env)
            legacy = spool.session_env(env, "legacy")
            if ConnectedSession.from_state((spool.read_state(legacy) or {}).get("connected")) is not None:
                candidates.insert(0, legacy)
            requested = False
            for scoped in candidates:
                candidate = spool.read_state(scoped) or {}
                if repo_root is not None and str(repo_root.resolve()) not in candidate.get("repos", []):
                    continue
                requested = request_delivery(scoped, repo_root=repo_root) or requested
            if candidates:
                return requested
        state = spool.read_state(env) or {}
        capture_id: str
        if attachment is not None:
            capture_id = attachment.capture_id
        else:
            connected = ConnectedSession.from_state(state.get("connected"))
            if resolve_connection(env) is None or connected is None:
                return False
            raw_capture_id = state.get("capture_id")
            if not isinstance(raw_capture_id, str) or not raw_capture_id:
                return False
            capture_id = raw_capture_id
        env = spool.session_env(env, capture_id)
        if repo_root is not None:
            spool.append(env, capture_id, [], repo_root=repo_root)
        spool.update_state(env, capture_id, deliver=True, deliver_asked=secrets.token_hex(8))
        notify(env)
        return True
    except Exception as exc:
        note_trouble("cloud_capture", exc, env)
        return False


# ---------------------------------------------------------------------------
# Flush
# ---------------------------------------------------------------------------


def _batch(state: dict, events: list[dict]) -> dict[str, Any]:
    return {
        "contract": CONTRACT,
        "contract_version": CONTRACT_VERSION,
        "source": {"product": SOURCE_PRODUCT, "version": _version()},
        "collector_id": state["collector_id"],
        "events": events,
        # The newest only, so a long session's batches stay small: delivering a Receipt links it as well.
        "links": [link for link in (state.get("links") or []) if isinstance(link, dict)][-spool.BATCH_LINKS :],
    }


def _backoff(env: dict | os._Environ | None, capture_id: str, state: dict, now: float) -> None:
    failures = int(state.get("failures") or 0) + 1
    wait = min(_BACKOFF_MIN_SECONDS * (2 ** (failures - 1)), _BACKOFF_MAX_SECONDS)
    spool.update_state(env, capture_id, failures=failures, backoff_until=now + wait)


def _deliver(
    env: dict | os._Environ | None, link: Any, client: Any, state: dict, history: PassRecords | None = None,
) -> dict[str, Any] | None:
    """Deliver finalised Receipts and later verification through the selected capture transport."""
    from openshard.sync import client as sync_client
    totals: dict[str, Any] = {"sent": 0, "created": 0, "duplicate": 0, "conflict": 0, "rejected": 0, "pending": 0,
                              "in_progress": 0, "evidence_recorded": 0, "usage_recorded": 0, "usage_pending": 0, "stopped": None}
    for repo in [r for r in (state.get("repos") or []) if isinstance(r, str)]:
        root = Path(repo)
        receipt_ids = frozenset(item["receipt_id"] for item in state.get("links", [])
                                if isinstance(item, dict) and isinstance(item.get("receipt_id"), str))
        report = sync_client.flush(root, env=env, link=link, transport=client,
                                   limit=spool.BATCH_LINKS, receipt_ids=receipt_ids, reuse=history)
        for key in ("sent", "created", "duplicate", "conflict", "rejected", "pending", "in_progress",
                    "evidence_recorded", "usage_recorded", "usage_pending"):
            totals[key] += int(getattr(report, key, 0) or 0)
        totals["stopped"] = totals["stopped"] or report.stopped
    return totals


def _left_out(
    env: dict | os._Environ | None, state: dict, connected: ConnectedSession, cut: str, history: PassRecords | None,
) -> list[dict]:
    """The session's Receipts made after *cut*, where an older version stopped linking without saying so.

    Only Receipts that can belong to nobody else: when another capture on this
    machine names the same session (the organisation was changed), nothing says
    which of the two they were made for, so none is taken.
    """
    from openshard.history.store import load_history
    from openshard.sync.client import HISTORY_RELPATH

    for scoped in spool.connected_envs(env):
        other = spool.read_state(scoped) or {}
        told = ConnectedSession.from_state(other.get("connected"))
        if (other.get("capture_id") != state.get("capture_id") and told is not None
                and told.external_session_id == connected.external_session_id):
            return []
    found: list[dict] = []
    for repo in [r for r in (state.get("repos") or []) if isinstance(r, str)]:
        for entry in load_history(Path(repo) / HISTORY_RELPATH, coerce=True, reuse=history):
            raw = entry.get("capture")
            capture = raw if isinstance(raw, dict) else {}
            if (capture.get("session_id") == connected.external_session_id
                    and str(capture.get("agent"))[:80] == connected.agent and isinstance(entry.get("timestamp"), str)):
                found.append(entry)
    found.sort(key=lambda e: e["timestamp"])
    at = next((i for i, e in enumerate(found) if e.get("receipt_id") == cut), None)
    return [] if at is None else found[at + 1 :]


def _asked(state: dict) -> tuple[Any, Any]:
    """Which request for delivery *state* holds: a finished Receipt or ``request_delivery`` makes a new one."""
    return state.get("collector_id"), state.get("deliver_asked")


def _wants_look(scope: str, state: dict, current: float, heartbeat: bool) -> bool:
    """False when delivery is not wanted, or this process just looked and nobody has asked since.

    A look parses the whole history, and ``deliver`` stays set all through an
    open session. Skipping leaves it set, and lasts ``HEARTBEAT_SECONDS`` at most; a heartbeat pass always looks.
    """
    if not state.get("deliver"):
        return False
    asked, looked_at = _looked.get(scope, (None, 0.0))
    if heartbeat or asked != _asked(state) or not 0 <= current - looked_at < HEARTBEAT_SECONDS:
        return True
    _look_due[scope] = looked_at + HEARTBEAT_SECONDS
    return False


def _note_look(scope: str, asked: tuple[Any, Any], current: float, receipts: dict[str, Any] | None) -> bool:
    """Remember a look that left nothing to retry; forget the scope after any other. True when all is delivered.

    *asked* is what was asked for before the look, so a Receipt finished during it is looked for again.
    """
    _look_due.pop(scope, None)
    if receipts is None or any(receipts.get(key) for key in ("stopped", "pending", "usage_pending")):
        _looked.pop(scope, None)
        return False
    _looked[scope] = (asked, current)
    return not receipts.get("in_progress")


def _skipped_look_due() -> bool:
    """True once for each skipped look whose time has come; a flush that cannot look then waits for the heartbeat."""
    due = [scope for scope, at in _look_due.items() if time.time() >= at]
    for scope in due:
        del _look_due[scope]
    return bool(due)


def _flush_sessions(scopes: list[dict[str, str]], **asked: Any) -> RemoteFlushReport:
    """Flush each session on its own, sharing one parse of a history between the sessions recorded in it."""
    from openshard.history.store import PassRecords

    total, history = RemoteFlushReport(), PassRecords()
    for scoped in scopes:
        total.add(flush(scoped, history=history, **asked))
    return total


def flush(
    env: dict | os._Environ | None = None,
    *,
    client: Any = None,
    now: float | None = None,
    deliver: bool | None = None,
    heartbeat: bool = False,
    history: PassRecords | None = None,
) -> RemoteFlushReport:
    """Send what the spool holds. Idempotent and safe to run as often as you like. Never raises.

    *deliver*: True always delivers Receipts, False never, None (default)
    only when the spool state asks for it (a session ended, or
    ``openshard verify`` ran) and, without *heartbeat*, this process has not
    just looked (``_wants_look``). *history* is shared by ``_flush_sessions``.
    """
    # Flush every connected session independently; no shared queue can replace another.
    source = os.environ if env is None else env
    if spool._SCOPE_ENV not in source and resolve_attachment(env) is None:
        scopes = spool.connected_envs(env)
        legacy = spool.session_env(env, "legacy")
        if spool.read_state(legacy) is not None:
            scopes.insert(0, legacy)
        if scopes:
            return _flush_sessions(scopes, client=client, now=now, deliver=deliver, heartbeat=heartbeat)
    report = RemoteFlushReport()
    try:
        attachment = resolve_attachment(env)
        state_before = spool.read_state(env) or {}
        connection = None
        connected = None
        capture_id: str
        if attachment is not None:
            capture_id = attachment.capture_id
        else:
            connection = resolve_connection(env)
            connected = ConnectedSession.from_state(state_before.get("connected"))
            raw_capture_id = state_before.get("capture_id")
            if connection is None or connected is None or not isinstance(raw_capture_id, str) or not raw_capture_id:
                report.stopped = "not_attached"
                return report
            capture_id = raw_capture_id
            report.attached = True
            if capture_id != connected_sink_id(connection, connected):
                report.stopped = "connection_changed"
                report.pending = spool.pending_count(env)
                return report
        report.attached = True
        current = now if now is not None else time.time()

        from openshard.history.jsonl_store import LockTimeoutError, history_file_lock

        lock_target = spool.spool_dir(env) / "flush"
        spool.spool_dir(env).mkdir(parents=True, exist_ok=True)
        try:
            lock = history_file_lock(lock_target, timeout=_FLUSH_LOCK_TIMEOUT)
            lock.__enter__()
        except LockTimeoutError:
            report.stopped = "busy"
            report.pending = spool.pending_count(env)
            return report
        try:
            state = spool.update_state(env, capture_id, last_attempt_at=spool.now_stamp())
            report.repos = [r for r in (state.get("repos") or []) if isinstance(r, str)]
            if state.get("stopped") == STOP_UNAUTHORIZED:
                report.stopped = STOP_UNAUTHORIZED
                report.pending = spool.pending_count(env)
                return report
            until = state.get("backoff_until")
            if isinstance(until, (int, float)) and current < until:
                report.stopped = "backoff"
                report.pending = spool.pending_count(env)
                return report
            if client is None:
                if attachment is not None:
                    from openshard.remote.transport import RemoteCaptureClient

                    client = RemoteCaptureClient(attachment, user_agent=f"openshard/{_version()}")
                else:
                    from openshard.connected.transport import ConnectedCaptureClient

                    assert connection is not None and connected is not None
                    client = ConnectedCaptureClient(connection, connected, user_agent=f"openshard/{_version()}")

            cut = spool.former_cut(state)
            if cut is not None and connected is not None:
                state = spool.add_links(env, capture_id, _left_out(env, state, connected, cut, history))

            contacted = False
            while report.batches < _MAX_BATCHES_PER_FLUSH and state.get("stopped") != STOP_FULL:
                events, state = spool.pending(env, capture_id)
                if not events:
                    break
                outcome = _send_batch(env, capture_id, client, state, events, report)
                if outcome != "ok":
                    report.stopped = outcome
                    if outcome == "unavailable":
                        _backoff(env, capture_id, state, current)
                    break
                contacted = True

            activity_at = state.get("activity_at")
            active = (activity_at is None and attachment is not None) or (
                isinstance(activity_at, (int, float)) and current - activity_at < 15 * 60
            )
            if report.stopped is None and not contacted and heartbeat and active:
                result = client.send_events(_batch(state, []))
                if result.accepted:
                    report.heartbeat = True
                    spool.update_state(env, capture_id, last_contact_at=spool.now_stamp(), failures=0, backoff_until=None)
                elif result.kind == "unauthorized":
                    spool.update_state(env, capture_id, stopped=STOP_UNAUTHORIZED)
                    report.stopped = STOP_UNAUTHORIZED
                report.retry_soon = not result.accepted

            state = spool.read_state(env) or state
            scope, asked = str(spool.spool_dir(env)), _asked(state)
            wants = _wants_look(scope, state, current, heartbeat) if deliver is None else deliver
            if wants and report.stopped in (None, STOP_FULL):
                from openshard.sync.config import SOURCE_ENV, PlatformLink

                if attachment is not None:
                    delivery_link = PlatformLink(
                        endpoint=attachment.capture_url,
                        organisation_id=attachment.organisation_id or f"remote-capture:{attachment.capture_id}",
                        api_key=attachment.token,
                        linked_at=None,
                        source=SOURCE_ENV,
                    )
                else:
                    assert connection is not None
                    delivery_link = PlatformLink(
                        endpoint=connection.endpoint,
                        organisation_id=connection.organisation_id,
                        api_key=connection.token,
                        linked_at=None,
                        source=SOURCE_ENV,
                    )
                report.receipts = _deliver(env, delivery_link, client, state, history)
                settled = _note_look(scope, asked, current, report.receipts)
                if settled and state.get("deliver") and _asked(spool.read_state(env) or state) == asked:
                    spool.update_state(env, capture_id, deliver=False)
            report.pending = spool.pending_count(env)
            return report
        finally:
            lock.__exit__(None, None, None)
    except Exception as exc:
        note_trouble("cloud_capture", exc, env)
        report.stopped, report.retry_soon = report.stopped or "error", True
        return report


def _send_batch(
    env: dict | os._Environ | None, capture_id: str, client: Any, state: dict, events: list[dict],
    report: RemoteFlushReport,
) -> str:
    """Send one batch and settle it. Returns ``ok`` or why the flush must stop."""
    result = client.send_events(_batch(state, events))
    report.batches += 1
    last_seq = events[-1]["seq"]
    if result.accepted:
        spool.acknowledge(env, capture_id, last_seq, sent=len(events))
        witness = wire_witness(result.details)
        _keep_witness(env, capture_id, witness)
        if witness is not None:  # only a returned acknowledgement makes these Events witnessed
            _note_witnessed(env, capture_id, events)
        report.events_sent += len(events)
        return "ok"
    if result.kind == "unauthorized":
        spool.update_state(env, capture_id, stopped=STOP_UNAUTHORIZED)
        return STOP_UNAUTHORIZED
    if result.kind == "conflict":
        spool.update_state(env, capture_id, stopped=STOP_FULL)
        return STOP_FULL
    if result.kind == "rejected":
        if len(events) == 1:
            spool.acknowledge(env, capture_id, last_seq, rejected=1)
            report.events_rejected += 1
            return "ok"
        # One Event in the batch is unacceptable: find it without losing the others.
        for event in events:
            outcome = _send_batch(env, capture_id, client, state, [event], report)
            if outcome != "ok":
                return outcome
        return "ok"
    return "unavailable"


# ---------------------------------------------------------------------------
# The witness acknowledgement an accepted batch may carry
# ---------------------------------------------------------------------------

_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[0-9:.]+(?:Z|[+-]\d{2}:?\d{2})?$")
_CHAIN_HEAD_RE = re.compile(r"^[A-Za-z0-9:_-]{16,128}$")
_MAX_WITNESS_SIG_BYTES = 4096


def _seq(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def wire_witness(body: object) -> dict[str, Any] | None:
    """The ``witness`` block of an accepted append response, bounded, or None when absent or unusable.

    ``seq_to`` is the Platform's position for the batch's last Event in this
    capture's chain, so it counts the Events the Platform says it holds.
    Nothing is checked cryptographically here; ``sig`` is kept as received
    (bounded) for a later offline check.
    """
    block = body.get("witness") if isinstance(body, dict) else None
    if not isinstance(block, dict):
        return None
    seq_to = _seq(block.get("seq_to"))
    seq_from = block.get("seq_from")
    if seq_to < 1 or (seq_from is not None and not 1 <= _seq(seq_from) <= seq_to):
        return None
    chain_head, received_at, sig = block.get("chain_head"), block.get("received_at"), block.get("sig")
    try:
        sig = sig if isinstance(sig, dict) and len(json.dumps(sig)) <= _MAX_WITNESS_SIG_BYTES else None
    except (TypeError, ValueError):
        sig = None
    return {
        "seq_from": seq_from,
        "seq_to": seq_to,
        "chain_head": chain_head if isinstance(chain_head, str) and _CHAIN_HEAD_RE.fullmatch(chain_head) else None,
        "received_at": received_at if isinstance(received_at, str) and _STAMP_RE.fullmatch(received_at) else None,
        "sig": sig,
    }


def _keep_witness(env: dict | os._Environ | None, capture_id: str, witness: dict[str, Any] | None) -> None:
    """Keep *witness* in spool state, unless an earlier acknowledgement already reached further.

    Bookkeeping only: the batch is already acknowledged, so a state write
    that fails (lock timeout, disk) loses this acknowledgement, not Events.
    """
    if witness is None:
        return
    try:
        held = (spool.read_state(spool.session_env(env, capture_id)) or {}).get("witness")
        if isinstance(held, dict) and _seq(held.get("seq_to")) > witness["seq_to"]:
            return
        spool.update_state(env, capture_id, witness={**witness, "acknowledged_at": spool.now_stamp()})
    except OSError:  # TimeoutError (the spool lock) is an OSError too
        return


def _note_witnessed(env: dict | os._Environ | None, capture_id: str, events: list[dict]) -> None:
    """Bookkeeping only, like ``_keep_witness``: a failed write leaves Events un-witnessed locally."""
    try:
        spool.record_witnessed(env, capture_id, [e.get("event_id") for e in events])
    except OSError:
        return


def _ago(seconds: float) -> str:
    if seconds < 60:
        return f"{int(seconds)}s ago"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} d ago"


def witness_status(state: object, *, now: datetime | None = None) -> dict[str, Any]:
    """What a spool knows about the hosted witness: ``acknowledged``, ``not_connected`` or ``unknown``.

    Only an acknowledgement the Platform returned counts. Events sent
    without one leave the witness unknown, never assumed.
    """
    state = state if isinstance(state, dict) else {}
    block = state.get("witness")
    count = _seq(block.get("seq_to")) if isinstance(block, dict) else 0
    if isinstance(block, dict) and count:
        stamp = block.get("acknowledged_at")
        try:
            when = datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
            last = f"last {_ago(max(((now or datetime.now(UTC)) - when).total_seconds(), 0.0))}"
        except ValueError:
            last = "last time unknown"
        noun = "event" if count == 1 else "events"
        return {"state": "acknowledged", "events": count, "acknowledged_at": stamp,
                "text": f"{count} {noun} acknowledged \u00b7 {last}"}
    if not state.get("last_contact_at"):
        return {"state": "not_connected", "events": None, "acknowledged_at": None, "text": "not connected"}
    return {"state": "unknown", "events": None, "acknowledged_at": None,
            "text": "unknown (the Platform has not returned a witness acknowledgement)"}


# ---------------------------------------------------------------------------
# Asking for a flush without waiting for it
# ---------------------------------------------------------------------------


def _spawn_detached_flusher(env: dict | os._Environ | None) -> bool:
    argv = [sys.executable, "-m", "openshard.cli.entrypoint", "remote", "flush", "--background"]
    child_env = dict(os.environ if env is None else env)
    kwargs: dict = {
        "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
        "env": child_env, "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(argv, **kwargs)  # noqa: S603 - fixed argv, no shell
    return True


def notify(env: dict | os._Environ | None = None) -> None:
    """Ask for a flush soon. Returns immediately; never raises.

    Inside the capture service the flusher thread is woken. Anywhere else a
    detached one-shot flusher is started, at most one per
    ``FLUSH_INTERVAL_SECONDS``: it waits a moment so that a burst of hooks
    becomes one batch, drains the spool and exits.
    """
    try:
        if _background_active:
            _wake.set()
            return
        source = os.environ if env is None else env
        if source.get("OPENSHARD_REMOTE_NO_SPAWN"):
            return
        state = spool.read_state(env) or {}
        last = state.get("last_spawn_at")
        current = time.time()
        if isinstance(last, (int, float)) and current - last < FLUSH_INTERVAL_SECONDS:
            return
        attachment = resolve_attachment(env)
        capture_id: str
        if attachment is not None:
            capture_id = attachment.capture_id
        else:
            connected = ConnectedSession.from_state(state.get("connected"))
            connection = resolve_connection(env)
            raw_capture_id = state.get("capture_id")
            if connection is None or connected is None or not isinstance(raw_capture_id, str) or not raw_capture_id:
                return
            capture_id = raw_capture_id
        spool.update_state(env, capture_id, last_spawn_at=current)
        _spawn_detached_flusher(env)
    except Exception as exc:
        note_trouble("cloud_capture", exc, env)


def _retryable_work(report: RemoteFlushReport) -> bool:
    """Queued Events and Receipt delivery both survive transient failures."""
    if report.stopped not in (None, "backoff", "unavailable", "busy"):
        return False
    receipts = report.receipts or {}
    stopped = receipts.get("stopped")
    if stopped and stopped != "paused: unavailable":
        return False
    return bool(report.pending or receipts.get("pending") or receipts.get("usage_pending")
                or stopped == "paused: unavailable")


def run_background_flusher(env: dict | os._Environ | None = None, *, settle_seconds: float = 2.0, max_seconds: float = 120.0) -> RemoteFlushReport:
    """The detached one-shot flusher: let a burst settle, then flush until drained (or stopped)."""
    deadline = time.time() + max_seconds
    time.sleep(max(0.0, settle_seconds))
    report = flush(env)
    while _retryable_work(report) and time.time() < deadline:
        time.sleep(1.0)
        report = flush(env)
    return report


def flush_periodically(stop: threading.Event, *, env: dict | os._Environ | None = None) -> None:
    """The capture service's flusher thread: flush shortly after every Event, heartbeat while idle.

    One bad moment (a file that could not be read, a full disk) is noted and the
    next tick tries again. It must not end the thread: nothing would be sent for
    the rest of the session, and nothing would say so.
    """
    global _background_active
    _background_active = True
    last_pass = 0.0
    try:
        while not stop.is_set():
            with carry_on("cloud_capture", env):
                last_pass = _flush_tick(stop, env, last_pass)
                continue
            stop.wait(FLUSH_INTERVAL_SECONDS)  # only after a failure
    finally:
        _background_active = False
        _looked.clear()  # the last pass always looks
        with carry_on("cloud_capture", env):
            flush(env)


def _flush_tick(stop: threading.Event, env: dict | os._Environ | None, last_pass: float) -> float:
    """One wait and, when there is something to send or a heartbeat pass is due, one flush.

    Returns when the Platform last heard from us, or when a due heartbeat pass
    last found nothing to send. A pass that left a heartbeat unaccepted, or hit
    a stop that may clear by itself, is not such a pass, so the next tick tries again.
    """
    woke = _wake.wait(FLUSH_INTERVAL_SECONDS)
    if stop.is_set():
        return last_pass
    if woke:
        _wake.clear()
        # Let the burst that woke us finish arriving.
        stop.wait(min(1.0, FLUSH_INTERVAL_SECONDS))
    if resolve_attachment(env) is None:
        state = spool.read_state(env) or {}
        if resolve_connection(env) is None or (
            ConnectedSession.from_state(state.get("connected")) is None and not spool.connected_envs(env)
        ):
            return last_pass
    since_pass = time.time() - last_pass
    due = since_pass >= HEARTBEAT_SECONDS
    if spool.pending_count(env) or woke or due or _skipped_look_due():
        report = flush(env, heartbeat=due)
        settled = due and not report.retry_soon and report.stopped not in _PASSING_STOPS
        if report.events_sent or report.heartbeat or settled:
            return time.time()
    return last_pass


__all__ = [
    "FLUSH_INTERVAL_SECONDS",
    "HEARTBEAT_SECONDS",
    "RemoteFlushReport",
    "flush",
    "flush_periodically",
    "notify",
    "record",
    "request_delivery",
    "run_background_flusher",
    "wire_witness",
    "witness_status",
]