"""Capture completeness: what OpenShard knows it did *not* see (v0.4.4).

Two separate questions, two separate answers:

* **Capture depth** (``history/shard.py``, unchanged): how deep OpenShard
  could ever observe or control this run. ``full`` for runs it executed
  itself, ``partial`` for sessions observed through an agent's hooks,
  ``unknown`` otherwise. This module reads it, it does not redefine it.
* **Completeness** (this module): within the evidence that integration is
  expected to deliver, is any evidence *known* to be lost?

    complete    no known loss -- not a claim that nothing was missed, only
                that every loss detector stayed at zero
    incomplete  evidence is known lost, corrupt or never delivered;
                ``reasons`` says what
    unknown     cannot be established (a record written before loss
                tracking existed, or of unknown origin)

Hook records written by this version store ``capture.completeness =
{"status", "reasons"}``; everything else is derived at read time and
labelled ``derived``. "Everything OpenShard observed" must never read as
"everything", and a healthy partial capture must never read as a full one.

Reasons (``kind`` values) and what produces them:

* ``corrupt_queued_event`` -- a line in the durable capture queue could not
  be decoded; the bytes were quarantined (capture service).
* ``dropped_hook_events`` -- hook events beyond the per-session buffer cap
  were counted but not staged (``capture.hook_events_dropped``).
* ``session_end_not_observed`` -- the session went idle for so long that
  its buffer was swept without a SessionEnd; a later hook may still arrive.
* ``git_outcome_unavailable`` -- the session's end-of-session git state
  (end HEAD, commits it created, their pull request) could not be read
  when it was finalised, so the commit is unknown -- never "no commit".
* ``integration_limitation`` -- the agent integration cannot deliver a
  kind of evidence at all (documented per agent).
* ``tool_calls_without_hook`` -- successful tool calls the session's own
  transcript shows outnumber the tool hooks that arrived (Claude Code hooks
  fail open; ``adapters/claude_hook_coverage.py``).
* ``hook_events_stopped`` -- the transcript continued well after the last
  hook arrived; ``detail`` gives both times.
* ``stopped_on_error`` / ``stopped_at_cap`` -- the agent reported that a turn
  ended on an API error, or at its output limit, instead of completing
  (Claude Code ``StopFailure``; ``adapters/claude_stop_failure.py``).
* ``started_partway`` -- capture began in the middle of a turn (Openshard was
  installed or enabled while the agent was working), so what it did and spent
  before that is not in the record (``adapters/claude_hook_coverage.py``).

Nothing here infers a loss: every reason is backed by a counter the
capture path incremented when it happened, or by the agent's own transcript
showing work the hook stream lacks. There is no score.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from openshard.history.shard import (
    CAPTURE_FULL,
    CAPTURE_PARTIAL,
    CAPTURE_UNKNOWN,
    derive_shard_identity,
)

COMPLETENESS_COMPLETE = "complete"
COMPLETENESS_INCOMPLETE = "incomplete"
COMPLETENESS_UNKNOWN = "unknown"
VALID_STATUSES = frozenset({COMPLETENESS_COMPLETE, COMPLETENESS_INCOMPLETE, COMPLETENESS_UNKNOWN})
# Pre-release spellings of a stored "no known loss" status; read as complete.
_LEGACY_COMPLETE_STATUSES = frozenset({CAPTURE_FULL, CAPTURE_PARTIAL})

REASON_CORRUPT_QUEUED_EVENT = "corrupt_queued_event"
REASON_DROPPED_HOOK_EVENTS = "dropped_hook_events"
REASON_SESSION_END_NOT_OBSERVED = "session_end_not_observed"
REASON_INTEGRATION_LIMITATION = "integration_limitation"
REASON_GIT_OUTCOME_UNAVAILABLE = "git_outcome_unavailable"
# Historical Ingestion v1: source records the parser could not read
# (malformed, oversized or of an unknown type), counted, never guessed at.
REASON_UNPARSED_SOURCE_RECORDS = "unparsed_source_records"
# A buffer idle for an hour was sealed without a session end (the session may have continued).
REASON_SESSION_IDLE_SEALED = "session_idle_sealed"
# Silent hooks: the agent's transcript shows work no hook delivered.
REASON_TOOL_CALLS_WITHOUT_HOOK = "tool_calls_without_hook"
REASON_HOOK_EVENTS_STOPPED = "hook_events_stopped"
# Capture began in the middle of a turn: what the agent did and spent before that is not in the record.
REASON_STARTED_PARTWAY = "started_partway"
# How a turn ended when it did not complete, as the agent reported it.
REASON_STOPPED_ON_ERROR = "stopped_on_error"
REASON_STOPPED_AT_CAP = "stopped_at_cap"
VALID_REASONS = frozenset({
    REASON_TOOL_CALLS_WITHOUT_HOOK, REASON_HOOK_EVENTS_STOPPED,
    REASON_STOPPED_ON_ERROR, REASON_STOPPED_AT_CAP, REASON_STARTED_PARTWAY,
    REASON_SESSION_IDLE_SEALED,
    REASON_CORRUPT_QUEUED_EVENT, REASON_DROPPED_HOOK_EVENTS,
    REASON_SESSION_END_NOT_OBSERVED, REASON_INTEGRATION_LIMITATION,
    REASON_UNPARSED_SOURCE_RECORDS, REASON_GIT_OUTCOME_UNAVAILABLE,
})

_MAX_REASONS = 8

# Reasons that say how a session or turn *ended*, not that tool events within
# its window went missing: an idle-sealed or end-less segment still received
# every hook up to its last activity (a later hook opens a new segment), so
# "no check command observed" there is a real "not run", not "unknown".
# Any other reason (dropped or corrupt events, silent hooks) can hide a check.
_LIFECYCLE_ONLY_REASONS = frozenset({REASON_SESSION_END_NOT_OBSERVED, REASON_SESSION_IDLE_SEALED})


def may_hide_tool_events(reasons: Iterable[object]) -> bool:
    """True when any *reasons* entry could mean a tool event in the window was not observed.

    Unknown or malformed entries count as possible loss (fail closed).
    """
    for r in reasons:
        kind = r.get("kind") if isinstance(r, dict) else None
        if kind not in _LIFECYCLE_ONLY_REASONS:
            return True
    return False


_MAX_DETAIL = 160


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def reason_detail(kind: str, count: int) -> str:
    """The human sentence for one reason. Static vocabulary, no free text."""
    if kind == REASON_CORRUPT_QUEUED_EVENT:
        return f"{count} queued {_plural(count, 'event', 'events')} could not be decoded"
    if kind == REASON_DROPPED_HOOK_EVENTS:
        return f"{count} hook {_plural(count, 'event was', 'events were')} dropped (buffer full)"
    if kind == REASON_SESSION_END_NOT_OBSERVED:
        return "session end was not observed"
    if kind == REASON_INTEGRATION_LIMITATION:
        return "the integration cannot deliver some evidence"
    if kind == REASON_GIT_OUTCOME_UNAVAILABLE:
        return "end-of-session git state (commits, pull request) could not be read"
    if kind == REASON_SESSION_IDLE_SEALED:
        return "sealed after an hour without activity; no session end was observed"
    if kind == REASON_TOOL_CALLS_WITHOUT_HOOK:
        return f"{count} {_plural(count, 'tool call', 'tool calls')} in the transcript reached no hook"
    if kind == REASON_HOOK_EVENTS_STOPPED:
        return "hooks stopped arriving while the session continued"
    if kind == REASON_STARTED_PARTWAY:
        return "capture started partway through the turn: earlier work, tokens and cost are not included"
    if kind == REASON_STOPPED_ON_ERROR:
        return "the agent reported the turn stopped on an error"
    if kind == REASON_STOPPED_AT_CAP:
        return "the agent reported the turn stopped at its output limit"
    if kind == REASON_UNPARSED_SOURCE_RECORDS:
        return f"{count} source {_plural(count, 'record', 'records')} could not be parsed"
    return kind


def make_reason(kind: str, count: int = 1, detail: str | None = None) -> dict:
    n = int(count) if isinstance(count, int) and count > 0 else 1
    text = detail if isinstance(detail, str) and detail else reason_detail(kind, n)
    return {"kind": kind, "count": n, "detail": text[:_MAX_DETAIL]}


def merge_reasons(reasons: Iterable[dict]) -> list[dict]:
    """Sum counts per kind, keep first-seen order, bounded, validated."""
    merged: dict[str, dict] = {}
    for raw in reasons:
        if not isinstance(raw, dict):
            continue
        kind = raw.get("kind")
        if kind not in VALID_REASONS:
            continue
        count = raw.get("count")
        n = int(count) if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 1
        if kind in merged:
            merged[kind]["count"] += n
            merged[kind]["detail"] = reason_detail(kind, merged[kind]["count"])
        else:
            merged[kind] = make_reason(kind, n, raw.get("detail") if isinstance(raw.get("detail"), str) else None)
            if merged[kind]["detail"] != reason_detail(kind, n) and n > 1:
                merged[kind]["detail"] = reason_detail(kind, n)
    return list(merged.values())[:_MAX_REASONS]


_REASON_WORDS_RE = re.compile(r"[a-z][a-z_]{0,63}")


def _stored_reasons(raw: object) -> list[dict]:
    """The reasons of a stored block. Reasons an older writer stored as plain words are kept.

    A transcript reconstruction names its gaps that way (``git_state_not_observed``).
    Dropping one would turn a known gap into a claim that nothing is missing.
    """
    out: list[dict] = []
    words: list[str] = []
    unreadable = 0
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and item.get("kind") in VALID_REASONS:
            out.append(item)
        elif isinstance(item, str) and item in VALID_REASONS:
            out.append(make_reason(item))
        elif isinstance(item, str) and _REASON_WORDS_RE.fullmatch(item):
            words.append(item.replace("_", " "))
        else:
            unreadable += 1
    if words or unreadable:
        known = any(r["kind"] == REASON_INTEGRATION_LIMITATION for r in out)
        if not known:
            out.append(make_reason(REASON_INTEGRATION_LIMITATION, detail=", ".join(words) or None))
    return merge_reasons(out)


def build_completeness(reasons: Iterable[dict]) -> dict:
    """The stored block for a record this version writes: ``incomplete`` when
    any loss reason exists, else ``complete`` (every loss detector at zero)."""
    merged = merge_reasons(reasons)
    status = COMPLETENESS_INCOMPLETE if merged else COMPLETENESS_COMPLETE
    return {"status": status, "reasons": merged}


def derive_capture_completeness(entry: object) -> dict:
    """``{"depth", "status", "reasons", "derived"}`` for any record, old or new. Pure, never raises.

    ``depth`` is the unchanged capture depth from ``history/shard.py``. A
    completeness block stored by the writer (``capture.completeness``) is
    authoritative and returned with ``derived: False``. Otherwise:

    * a hook-observed record (depth ``partial``) that predates loss tracking
      is ``incomplete`` when its one pre-existing counter
      (``hook_events_dropped``) is non-zero, else ``unknown`` -- its writer
      could not detect the other kinds of loss, so no claim is made;
    * a run OpenShard executed itself (depth ``full``) is ``complete``:
      there is no capture queue to lose evidence in;
    * unknown origin is ``unknown``.

    Derived answers are labelled ``derived: True`` so a reader can tell a
    stored fact from a read-time reconstruction.
    """
    if not isinstance(entry, dict):
        return {"depth": CAPTURE_UNKNOWN, "status": COMPLETENESS_UNKNOWN, "reasons": [], "derived": True}
    _agent, _origin, depth = derive_shard_identity(entry)
    capture = entry.get("capture")
    capture = capture if isinstance(capture, dict) else {}
    stored = capture.get("completeness")
    if isinstance(stored, dict) and (
        stored.get("status") in VALID_STATUSES or stored.get("status") in _LEGACY_COMPLETE_STATUSES
    ):
        merged = _stored_reasons(stored.get("reasons"))
        status = stored["status"]
        if status in _LEGACY_COMPLETE_STATUSES:
            status = COMPLETENESS_INCOMPLETE if merged else COMPLETENESS_COMPLETE
        return {"depth": depth, "status": status, "reasons": merged, "derived": False}
    reasons: list[dict] = []
    dropped = capture.get("hook_events_dropped")
    if isinstance(dropped, int) and not isinstance(dropped, bool) and dropped > 0:
        reasons.append(make_reason(REASON_DROPPED_HOOK_EVENTS, dropped))
    if reasons:
        status = COMPLETENESS_INCOMPLETE
    elif depth == CAPTURE_FULL:
        status = COMPLETENESS_COMPLETE
    else:
        status = COMPLETENESS_UNKNOWN
    return {"depth": depth, "status": status, "reasons": merge_reasons(reasons), "derived": True}


def gaps_display(block: dict) -> str:
    """The ``Known gaps`` value: ``None known`` / the reasons / ``Unknown (…)``."""
    status = str(block.get("status") or COMPLETENESS_UNKNOWN)
    _reasons_raw = block.get("reasons")
    reasons: list = _reasons_raw if isinstance(_reasons_raw, list) else []
    if status == COMPLETENESS_INCOMPLETE:
        details = "; ".join(str(r.get("detail") or r.get("kind")) for r in reasons[:3] if isinstance(r, dict))
        return details or "evidence known lost"
    if status == COMPLETENESS_COMPLETE:
        return "None known"
    return "Unknown (record predates loss tracking)" if block.get("derived") else "Unknown"

