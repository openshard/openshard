"""Token usage three agents keep in their own session files: Grok Build's terminal, Goose and Factory Droid.

Their hooks carry no counts, but each saves them on this machine as it works:

* Grok Build: ``~/.grok/sessions/<folder>/<session>/usage.json``, one row per
  turn with a count per model. Its hook documents name that folder.
* Goose: the ``usage_ledger`` table of ``sessions.db``, one row per model call,
  with Goose's own price when it has one.
* Factory Droid: ``<session>.settings.json`` beside its transcript, running totals
  for the whole session, so they count only when the session began in this Receipt.

Only numbers, times and model ids are read, never a message. A row counts when
it ended inside this Receipt's window, so work done before Openshard was
watching is left out. An unreadable file or a shape this module does not know
gives no usage, never a guess.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openshard.adapters.capture_agents import AGENT_DROID, AGENT_GOOSE, AGENT_GROK_BUILD
from openshard.adapters.context_window import add_request

READS_SESSION_USAGE = frozenset({AGENT_GROK_BUILD, AGENT_GOOSE, AGENT_DROID})
_MAX_BYTES = 16 * 1024 * 1024
_MAX_ROWS = 20_000
_KEYS = ("input", "output", "cache_read")


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _epoch(value: object) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp()


def _counts(prompt: object, output: object, cached: object, written: object) -> dict[str, int | None] | None:
    """One row's counts, with cached tokens taken out of the prompt count that includes them."""
    total, out, read = _count(prompt), _count(output), _count(cached)
    write = _count(written)
    if total is None or out is None:
        return None
    if (read or 0) + (write or 0) > total:
        return None  # not the shape this module knows
    return {"input": total - (read or 0) - (write or 0), "output": out, "cache_read": read or 0, "cache_creation": write}


def _summary(rows: Iterable[tuple[str, dict[str, int | None] | None]]) -> dict[str, Any] | None:
    """Rows as the usage block ``claude_hooks`` prices and records, or None when there were none."""
    by_model: dict[str, dict[str, Any]] = {}
    totals: dict[str, Any] = {**dict.fromkeys(_KEYS, 0), "cache_creation": 0}
    messages, complete = 0, True
    for model, counts in rows:
        if counts is None:
            complete = False
            continue
        messages += 1
        row = by_model.setdefault(model, {**dict.fromkeys(_KEYS, 0), "cache_creation": 0, "messages": 0})
        row["messages"] += 1
        for target in (row, totals):
            for key in _KEYS:
                target[key] += counts[key]
            known = target["cache_creation"] is not None and counts["cache_creation"] is not None
            target["cache_creation"] = target["cache_creation"] + counts["cache_creation"] if known else None
    if not messages:
        return None
    for row in by_model.values():
        # Neither agent says how long a cache write lives, and the two prices differ.
        row["cache_creation_unsplit"] = row["cache_creation"] or 0
    return {"messages": messages, "totals": totals, "by_model": by_model, "complete": complete,
            **({} if complete else {"incomplete_reason": "malformed_session_usage"})}


def _grok(buf: Mapping[str, Any], since: float | None) -> dict[str, Any] | None:
    from openshard.adapters.steering_logs import log_file, valid_log_path

    raw = valid_log_path(AGENT_GROK_BUILD, buf.get("transcript_path"), buf.get("session_id"))
    if raw is None:
        return None
    path = log_file(AGENT_GROK_BUILD, raw).with_name("usage.json")
    if path.stat().st_size > _MAX_BYTES:
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("sessionId") != buf.get("session_id"):
        return None
    rows: list[tuple[str, dict[str, int | None] | None]] = []
    for turn in data.get("turns") or []:
        if not isinstance(turn, dict):
            continue
        ended = _epoch(turn.get("endedAt"))
        if since is not None and (ended is None or ended < since):
            continue
        models = turn.get("modelUsage")
        for model, used in (models.items() if isinstance(models, dict) else ()):
            rows.append((str(model)[:200], _counts(
                used.get("inputTokens"), used.get("outputTokens"),
                used.get("cachedReadTokens"), used.get("cacheCreationTokens"),
            ) if isinstance(used, dict) else None))
    return _summary(rows)


def _droid(buf: Mapping[str, Any], since: float | None) -> dict[str, Any] | None:
    from openshard.adapters.droid import first_reply_at, transcript

    log = transcript(buf.get("transcript_path"), buf.get("session_id"))
    if log is None:
        return None
    first = _epoch(first_reply_at(log))
    if since is not None and (first is None or first < int(since)):
        return None  # the totals include work from before this Receipt, and can't be split
    path = log.with_suffix(".settings.json")
    if path.stat().st_size > _MAX_BYTES:
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    used = data.get("tokenUsage") if isinstance(data, dict) else None
    models = used.get("byModel") if isinstance(used, dict) else None
    rows = [(str(model)[:200], _droid_counts(row)) for model, row in (models.items() if isinstance(models, dict) else ())]
    return _summary(rows)


def _droid_counts(row: object) -> dict[str, int | None] | None:
    """One model's counts. Droid's input leaves cached tokens out.

    Droid says it leaves calls through Factory's own keys at zero for some
    organisations, so a model that was called but has no tokens is unknown.
    """
    if not isinstance(row, dict):
        return None
    counts = {"input": _count(row.get("inputTokens")), "output": _count(row.get("outputTokens")),
              "cache_read": _count(row.get("cacheReadTokens")), "cache_creation": _count(row.get("cacheCreationTokens"))}
    if any(counts[k] is None for k in _KEYS) or not any(counts.values()):
        return None
    return counts


def goose_db() -> Path:
    root = os.environ.get("GOOSE_PATH_ROOT")
    if root:
        return Path(root) / "data" / "sessions" / "sessions.db"
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Block" / "goose" / "data"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "goose"
    return base / "sessions" / "sessions.db"


def _goose(buf: Mapping[str, Any], since: float | None) -> dict[str, Any] | None:
    path = goose_db()
    if not path.is_file():
        return None
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=0.2)
    try:
        found = connection.execute(
            "SELECT u.model, u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens, "
            "u.created_timestamp, u.cost, s.provider_name FROM usage_ledger u JOIN sessions s ON s.id = u.session_id "
            "WHERE u.session_id = ? ORDER BY u.id LIMIT ?", (buf.get("session_id"), _MAX_ROWS),
        ).fetchall()
    finally:
        connection.close()
    rows, prices, provider = [], [], None
    context: dict[str, Any] = {}
    for model, prompt, output, read, write, at, cost, provider_name in found:
        seconds = at / 1000.0 if isinstance(at, int) and at > 1e11 else at
        # Goose stores whole seconds: compare in them, or a call in the starting second is lost.
        if since is not None and (not isinstance(seconds, (int, float)) or seconds < int(since)):
            continue
        rows.append((str(model or "unknown")[:200], _counts(prompt, output, read, write)))
        add_request(context, prompt)  # Goose's prompt count includes cached tokens; its sub-agents are sessions of their own
        prices.append(cost)
        provider = provider_name
    usage = _summary(rows)
    if usage is None:
        return None
    usage["context"] = context
    if isinstance(provider, str) and provider:
        usage["provider"] = provider[:80]
    # Goose's own price counts only when it priced every call: part of a bill is not the bill.
    if all(isinstance(p, float) and p > 0 for p in prices):
        usage["reported_usd"] = round(sum(prices), 6)
    return usage


def read_session_usage(agent: str, buf: Mapping[str, Any]) -> dict[str, Any] | None:
    """This Receipt's usage from *agent*'s own session file, or None. Never raises."""
    if agent not in READS_SESSION_USAGE:
        return None
    since = _epoch(buf.get("started_at"))
    try:
        return {AGENT_GROK_BUILD: _grok, AGENT_GOOSE: _goose, AGENT_DROID: _droid}[agent](buf, since)
    except (OSError, ValueError, RecursionError, sqlite3.Error):
        return None


__all__ = ["READS_SESSION_USAGE", "goose_db", "read_session_usage"]
