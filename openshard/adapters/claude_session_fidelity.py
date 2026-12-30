"""What a hook-captured Receipt says about a long or interrupted session.

Three facts a reader needs that the staging buffer used to blur:

* **Agent notifications are not prompts.** Claude Code delivers a finished
  background task (``<task-notification>``) or a sub-agent's report
  (``<agent-message ...>``) to the session as a queued prompt, so it fires
  ``UserPromptSubmit`` like anything the user typed. Those are counted as
  agent notifications; they never become the task and never count as a prompt.
  So are the status events that wake a Claude project thread.
* **No event is silently dropped.** The buffer keeps a bounded window of the
  session's Events (its opening Events and the most recent ones). Older
  Events past the window are appended to a local, append-only event log
  (``.openshard/event_log/<receipt id>.jsonl``) instead of being discarded;
  only a log write that fails is a capture loss.
* **Silent hooks are said as such.** Claude Code's hooks fail open, so the
  hash of the hook configuration installed when the session was first
  observed is recorded (``claude_hook_health``), and work the session's
  transcript shows but no hook delivered becomes a capture gap
  (``claude_hook_coverage``).
* **An idle seal is said as such.** A buffer idle past the sweep threshold
  (an hour by default) is sealed into its Receipt without a session end
  (``sweep_stale_buffers``, moved here from claude_hooks); the Receipt says
  it was sealed idle rather than reading as an ordinary in-progress session.

Nothing here stores a prompt, a command or output: notification detection
reads only the prompt's own tags, and archived Events are the same
scrubbed Events the Receipt already holds.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from openshard.history.receipt_evidence import (
    mint_session_nonce,
    recorded_session_nonce,
    session_nonce_or_none,
)
from openshard.util.trouble import note_trouble
from openshard.verification.gaming_signals import rebuilt_seen

PROMPT_SOURCE_AGENT_NOTIFICATION = "agent_notification"
_NOTIFICATION_PREFIXES = ("<task-notification>", "<agent-message ", "<agent-message>", "<teammate-message")

EVENT_HEAD_KEEP = 20  # the session's opening Events always stay in the Receipt
MAX_ARCHIVE_PENDING = 1_000  # Events waiting for the next buffer write
EVENT_LOG_DIRNAME = "event_log"
_MAX_EVENT_LOG_BYTES = 20 * 1024 * 1024

REASON_SESSION_IDLE_SEALED = "session_idle_sealed"
STALE_BUFFER_SECONDS = 60 * 60
MAX_STALE_SWEEP = 20
SWEEP_LOCK_TIMEOUT_SECONDS = 5.0
MAX_UNPRICED_MODELS = 8  # the Platform contract's limit


def prompt_source(prompt: str | None) -> str | None:
    """``agent_notification`` for a harness-delivered notification, else None (a user prompt)."""
    if not isinstance(prompt, str):
        return None
    head = prompt.lstrip()[:64]
    if head.startswith(_NOTIFICATION_PREFIXES) or _is_project_status(prompt.strip()):
        return PROMPT_SOURCE_AGENT_NOTIFICATION
    return None


# A Claude project thread is also woken by status events that no one wrote: a
# ``<wake>`` block, or a reminder that says it is not user input.
_RE_WAKE_ONLY = re.compile(r"<wake\s[^>]*>.*</wake\s*>", re.S)
_RE_REMINDER = re.compile(r"<system-(reminder|note)>.*?</system-\1>", re.S)
_WAKE_REQUEST_MARKS = ('from="human"', "<relay", "<cited")
_NOT_USER_INPUT = "<system-reminder>\n[SYSTEM NOTIFICATION - NOT USER INPUT]"


def _is_project_status(prompt: str) -> bool:
    """True when the whole prompt is a status event: no person's message, no relayed request, no other text."""
    rest = _RE_REMINDER.sub("", prompt).strip()
    if not rest:
        return prompt.startswith(_NOT_USER_INPUT)
    return _RE_WAKE_ONLY.fullmatch(rest) is not None and not any(mark in rest for mark in _WAKE_REQUEST_MARKS)


def no_usage_reason(buf: Mapping[str, Any], tokens_current: object) -> str | None:
    """Why the session's token totals can't be known, or None when nothing hides them.

    ``transcript_unavailable``: only the status line's last call was seen, or the agent named no
    transcript at all (some cloud sessions send an empty path), or Grok Build's, Goose's or Droid's own file has none. ``no_agent_reply_seen``: the agent
    was asked, but no reply, finished tool call or finished turn ever reached Openshard, so there is
    no usage to read and no model to name. Codex only: ``earlier_usage_not_separable``, a session picked
    up partway whose earlier total was not read or no longer fits, so this part can't be told apart; and
    ``transcript_has_no_usage``, a transcript with no token count Openshard can read.
    """
    if buf.get("tokens_scope") == "last_call":
        return "transcript_unavailable"
    if buf.get("agent") in ("grok_build", "goose", "droid") and not tokens_current:
        return "transcript_unavailable"  # their counts come from the session's own file (session_usage.py)
    if buf.get("agent") not in ("claude_code", "codex") or tokens_current:
        return None
    if not buf.get("transcript_path"):
        return "transcript_unavailable"
    if buf.get("prompt_count") and not any(buf.get(k) for k in ("turn_count", "tool_call_count", "tool_failure_count")):
        return "no_agent_reply_seen"
    if buf.get("agent") == "codex":
        return "earlier_usage_not_separable" if buf.get("codex_usage_baseline_required") else "transcript_has_no_usage"
    return None


def unpriced_reason(usage: Mapping[str, Any]) -> str:
    """Why recorded token usage has no list-price estimate."""
    if not usage.get("complete", True):
        return "usage_incomplete"
    if usage.get("surcharged"):
        return "usage_billed_beyond_list_rates"
    by_model = usage.get("by_model") or {}
    if "unknown" in by_model:
        return "model_not_identified"  # no model named, or several behind one total
    if any(isinstance(row, dict) and int(row.get("cache_creation_unsplit") or 0) for row in by_model.values()):
        return "cache_write_duration_not_reported"  # the 5m and 1h rates differ
    return "no_official_rate_for_usage"


def stamp_cost_gap(entry: dict, usage: Mapping[str, Any] | None, reason: str | None) -> None:
    """Record why *entry* has no cost, or, when only some models lack a list rate, what the others cost.

    A priced part is a lower bound, so ``capture.unpriced_models`` always names what it leaves
    out. Any other gap (incomplete usage, a surcharge, an unnamed model) keeps the cost unknown.
    """
    if reason is None:
        return
    capture = entry["capture"]
    part = _priced_part(usage) if usage and entry.get("estimated_cost") is None and unpriced_reason(usage) == reason else None
    if part is None:
        capture["cost_not_recorded_reason"] = reason
        return
    from openshard.models.pricing import COST_PROVENANCE_OFFICIAL_RATE

    entry["estimated_cost"], capture["unpriced_models"] = part
    entry["cost_provenance"] = COST_PROVENANCE_OFFICIAL_RATE
    capture.pop("cost_not_recorded_reason", None)


def _priced_part(usage: Mapping[str, Any]) -> tuple[float, list[str]] | None:
    """``(list-rate USD, models left out)`` when some models that did work have no official rate; else None."""
    from openshard.adapters.claude_hooks import _transcript_cost
    from openshard.models.pricing import official_rate

    if unpriced_reason(usage) != "no_official_rate_for_usage":
        return None
    rows = {m: r for m, r in (usage.get("by_model") or {}).items() if isinstance(r, Mapping)}
    left_out = [m for m, r in rows.items() if official_rate(m) is None
                and any(int(r.get(k) or 0) for k in ("input", "output", "cache_read", "cache_creation_5m", "cache_creation_1h"))]
    if not left_out or len(left_out) > MAX_UNPRICED_MODELS:
        return None
    usd = _transcript_cost({**usage, "by_model": {m: r for m, r in rows.items() if official_rate(m) is not None}})
    return (usd, left_out) if usd else None


def reported_cost(buf: Mapping[str, Any], total: float, baseline: float) -> float | None:
    """What the agent's own running cost grew by over this Receipt.

    Claude Code's status line repeats the session's last figure until it redraws, so a figure
    that did not move is no reading of this work, not proof that it was free: None, never $0.
    """
    spent = round(max(0.0, total - baseline), 6)
    return None if spent == 0 and buf.get("agent") == "claude_code" else spent


def cost_reason(tokens_reason: str | None, cost: float | None) -> str | None:
    """Why there is no cost: what hid the tokens hid it too, unless the status line still gave one."""
    return None if tokens_reason == "transcript_unavailable" and cost is not None else tokens_reason


def make_room(buf: dict, cap: int) -> bool:
    """Move the oldest Event after the opening window to the archive queue. False when it cannot."""
    events = buf.get("events")
    pending = buf.setdefault("events_archive_pending", [])
    if not isinstance(events, list) or not isinstance(pending, list) or len(events) <= EVENT_HEAD_KEEP:
        return False
    if len(pending) >= MAX_ARCHIVE_PENDING:
        return False
    while len(events) >= cap and len(events) > EVENT_HEAD_KEEP:
        pending.append(events.pop(EVENT_HEAD_KEEP))
    return True


def event_log_path(history_dir: Path, buf: dict) -> Path:
    """``<repo>/.openshard/event_log/<receipt id>.jsonl`` (the session id before a record exists)."""
    raw = buf.get("record")
    record: dict = raw if isinstance(raw, dict) else {}
    name = record.get("receipt_id") or buf.get("session_id") or "session"
    return history_dir / EVENT_LOG_DIRNAME / f"{name}.jsonl"


def flush_event_archive(history_dir: Path, buf: dict) -> None:
    """Append queued archived Events to the session's event log (*history_dir* is ``<repo>/.openshard``).

    A failed write is counted as dropped. Called before every record snapshot
    and every buffer write, so the record never counts an Event the log does
    not hold.
    """
    pending = buf.get("events_archive_pending")
    if not isinstance(pending, list) or not pending:
        buf.pop("events_archive_pending", None)
        return
    path = event_log_path(history_dir, buf)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size >= _MAX_EVENT_LOG_BYTES:
            raise OSError("event log full")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(ev, separators=(",", ":")) + "\n" for ev in pending))
            fh.flush()
            os.fsync(fh.fileno())
        buf["archived_events"] = int(buf.get("archived_events") or 0) + len(pending)
        buf["event_log"] = f".openshard/{EVENT_LOG_DIRNAME}/{path.name}"
    except OSError:
        buf["dropped_events"] = int(buf.get("dropped_events") or 0) + len(pending)
    buf.pop("events_archive_pending", None)


# Claude Code waits for these hooks before it goes on, so one arriving after a SessionEnd
# is work done after it (seen live: the session "ended" mid-turn and the turn went on),
# never a late echo of the ended session: it opens the next segment instead of being lost.
_CLAUDE_WORK_EVENTS = frozenset({"PostToolUse", "PostToolUseFailure"})


def work_after_end(agent: str, first_hook: str) -> bool:
    """True when *first_hook* after an ended session is new work, not a late hook of that session."""
    from openshard.adapters.capture_agents import AGENT_CLAUDE_CODE

    return agent == AGENT_CLAUDE_CODE and first_hook in _CLAUDE_WORK_EVENTS


def note_agent_notification(buf: dict) -> int:
    buf["agent_notification_count"] = int(buf.get("agent_notification_count") or 0) + 1
    return buf["agent_notification_count"]


def start_metadata(agent: str, repo_root: Path) -> dict[str, str]:
    """Extra ``session.started`` metadata: the installed hook configuration's hash (Claude Code only)."""
    from openshard.adapters.capture_agents import AGENT_CLAUDE_CODE
    from openshard.adapters.claude_hook_health import hook_config_hash

    digest = hook_config_hash(repo_root) if agent == AGENT_CLAUDE_CODE else None
    return {"hook_config_hash": digest} if digest else {}


def note_coverage_gaps(buf: dict, repo_root: Path | None = None) -> None:
    """Record work the transcript shows but no hook delivered (see claude_hook_coverage). Never raises."""
    from openshard.adapters.claude_hook_coverage import note_gaps

    note_gaps(buf, repo_root)


def _hook_config_hash(buf: dict) -> str | None:
    """The hash the ``session.started`` Event carries, or the one a rebuilt buffer kept."""
    for event in buf.get("events") or []:
        if isinstance(event, dict) and event.get("event_type") == "session.started":
            value = (event.get("metadata") or {}).get("hook_config_hash")
            if isinstance(value, str):
                return value
    value = buf.get("hook_config_hash")
    return value if isinstance(value, str) else None


def capture_status(buf: dict, ended: object) -> dict[str, Any]:
    """``capture.status`` (ended / idle / in_progress) and the extra facts below."""
    status = "ended" if ended else ("idle" if buf.get("idle_sealed_at") else "in_progress")
    return {"status": status, **capture_fields(buf)}


def rebuilt_counters(capture: dict) -> dict[str, Any]:
    """Buffer counters carried from a record into a buffer rebuilt from it (an idle seal is not: activity resumed)."""
    return {
        "dropped_events": int(capture.get("hook_events_dropped") or 0),
        "agent_notification_count": capture.get("agent_notification_count"),
        "archived_events": capture.get("hook_events_archived"),
        "event_log": capture.get("event_log"),
        "hook_config_hash": capture.get("hook_config_hash"),
        "gaming_seen": rebuilt_seen(capture),  # gaming-check observations (verification/gaming_signals)
    }


def session_nonce(carried: object = None) -> str:
    """The nonce for a new buffer's ``session.started`` Event: one carried over, else a fresh one.

    It lives in that Event's metadata, which the Receipt keeps (the opening
    Events are never archived away) and remote capture streams first, so a
    buffer rebuilt from its record keeps it without minting another. A
    ``--resume`` segment of an ended session carries the nonce the session
    started with, so one agent session binds to its remote-capture journal
    through one nonce (as it does through one ``session_key``).
    """
    return session_nonce_or_none(carried) or mint_session_nonce()


def carried_session_nonce(entry: dict) -> str | None:
    """The nonce an earlier Receipt of the same agent session started with, or None."""
    return recorded_session_nonce(entry)


def capture_fields(buf: dict) -> dict[str, Any]:
    """Extra ``capture`` facts for the Receipt; absent keys when there is nothing to say."""
    out: dict[str, Any] = {}
    if buf.get("agent_notification_count"):
        out["agent_notification_count"] = int(buf["agent_notification_count"])
    if buf.get("archived_events"):
        out["hook_events_archived"] = int(buf["archived_events"])
        out["event_log"] = buf.get("event_log")
    if buf.get("idle_sealed_at"):
        out["idle_sealed_at"] = buf["idle_sealed_at"]
    digest = _hook_config_hash(buf)
    if digest:
        out["hook_config_hash"] = digest
    return out


def summary_suffix(buf: dict) -> str:
    """Sentences appended to the Receipt summary."""
    parts = []
    notes = int(buf.get("agent_notification_count") or 0)
    if notes:
        parts.append(f" {notes} agent notification(s) delivered (not counted as prompts).")
    if buf.get("idle_sealed_at"):
        minutes = max(1, int(buf.get("idle_sealed_after_seconds") or STALE_BUFFER_SECONDS) // 60)
        parts.append(
            f" Sealed after {minutes} min without activity (last activity {buf.get('last_activity_at')});"
            " no session end was observed, and any later activity continues in a new segment that names this Receipt."
        )
    archived = int(buf.get("archived_events") or 0)
    if archived:
        parts.append(f" {archived} earlier event(s) kept in {buf.get('event_log')}.")
    return "".join(parts)


def sweep_stale_buffers(
    repo_root: Path, *, max_age_seconds: float = STALE_BUFFER_SECONDS, now: datetime | None = None,
    deadline_seconds: float | None = None,
) -> list[str]:
    """Fold and remove staging buffers of sessions idle for *max_age_seconds*.

    Called (outside the caller's own session lock) on SessionStart, and by
    Platform sync before it picks what to send (sync/client.py). A stale
    buffer is sealed into runs.jsonl as a partial segment --
    ``capture.session_end_observed`` stays False and no ``run.completed``
    Event is fabricated -- then removed; a later hook for that session
    opens a new Receipt segment. Returns the session ids
    folded. Never raises.
    """
    from openshard.adapters import claude_hooks as ch

    folded: list[str] = []
    started = time.monotonic()
    try:
        directory = ch.sessions_dir(repo_root)
        if not directory.is_dir():
            return folded
        from openshard.history.jsonl_store import LockTimeoutError, history_file_lock

        candidates = sorted(p for p in directory.glob("*.json") if p.is_file())
        for path in candidates[: MAX_STALE_SWEEP * 4]:
            if len(folded) >= MAX_STALE_SWEEP:
                break
            if deadline_seconds is not None and time.monotonic() - started >= deadline_seconds:
                break  # the rest are swept by the next sweep
            peek = ch._read_buffer(path)
            if peek is None:
                continue
            age = ch._seconds_since(peek.get("last_activity_at"), now)
            if age is None or age < max_age_seconds:
                continue
            sid = str(peek.get("session_id") or path.stem)
            if not ch._SESSION_ID_RE.match(sid):
                continue
            try:
                with history_file_lock(path, timeout=SWEEP_LOCK_TIMEOUT_SECONDS):
                    buf = ch._read_buffer(path)
                    if buf is None:
                        continue
                    age = ch._seconds_since(buf.get("last_activity_at"), now)
                    if age is None or age < max_age_seconds:
                        continue
                    if ch._has_activity(buf):
                        # Swept without a SessionEnd: say so on the record
                        # instead of leaving it looking normally finished.
                        losses = [r for r in (buf.get("capture_losses") or []) if isinstance(r, dict)]
                        if not any(r.get("kind") == ch.REASON_SESSION_END_NOT_OBSERVED for r in losses):
                            losses.append(ch.make_reason(ch.REASON_SESSION_END_NOT_OBSERVED))
                        buf["capture_losses"] = losses
                        buf["idle_sealed_at"] = ch._now()
                        buf["idle_sealed_after_seconds"] = int(max_age_seconds)
                        swept_entry, _ = ch._fold(buf, repo_root, finalize=True)
                        # The idle boundary seals a partial Receipt, not a session end.
                        # Reuse the existing remote spool and delivery path.
                        remote_events = ch._remote_capture_new_events(buf)
                        if remote_events is not None:
                            ch._remote_capture_record(
                                repo_root, remote_events, buf.get("record") or {}, swept_entry,
                                finalized=True,
                            )
                        ch._schedule_post_session_verify(repo_root, swept_entry)
                    path.unlink()
                folded.append(sid)
            except LockTimeoutError:
                continue  # its own process is writing it, so it is not stale
            except Exception as exc:
                note_trouble("capture", exc)
    except Exception as exc:
        note_trouble("capture", exc)
    return folded
