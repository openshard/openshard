"""The ``context_window`` block of a Receipt: how full the lead agent's context window was, or why that is unknown.

Capture writes it (``adapters/context_window.py``); this module re-checks it
for every reader. ``tokens`` is what the last request carried, ``start_tokens``
the first and ``peak_tokens`` the fullest. All are the agent's own counts
(``agent_reported``). A missing figure has a reason beside it and is never 0.
A record from before this block has none: absent means not recorded.

``made_of`` is what those tokens were, worked out from how much each request
grew (``adapters/context_parts.py``): Claude Code only. Its parts add up to
``tokens``, or it is left out.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

MAX_TOKENS = 1_000_000_000
SOURCES = ("claude_transcript", "codex_session_file", "opencode_plugin", "pi_extension", "goose_database")
WINDOW_SOURCES = ("claude_hook", "claude_status_line", "codex_session_file")
PARTS = ("already_there", "commands", "connectors", "files", "helpers", "messages", "other", "replies", "web")
_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _count(value: object, least: int = 1) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and least <= value <= MAX_TOKENS else None


def _reason(value: object) -> str:
    return value if isinstance(value, str) and _REASON_RE.match(value) else "unknown"


def _made_of(raw: object, tokens: object) -> dict[str, int] | None:
    if not isinstance(raw, Mapping):
        return None
    parts = {k: n for k in PARTS if (n := _count(raw.get(k))) is not None}
    if "already_there" not in parts or sum(parts.values()) != tokens:
        return None
    shared = _count(raw.get("split_by_size"))
    return {**parts, **({"split_by_size": shared} if shared is not None and shared <= sum(parts.values()) else {})}


def context_window_block(entry: Mapping[str, Any]) -> dict[str, Any] | None:
    """*entry*'s ``capture.context_window`` with only known fields and types, or None when it has none."""
    capture = entry.get("capture")
    raw = capture.get("context_window") if isinstance(capture, Mapping) else None
    if not isinstance(raw, Mapping) or raw.get("version") != 1:
        return None
    out: dict[str, Any] = {"version": 1, "evidence": "agent_reported"}
    readings = {k: _count(raw.get(k)) for k in ("tokens", "start_tokens", "peak_tokens", "requests")}
    peak = readings["peak_tokens"] or 0
    if all(readings.values()) and raw.get("source") in SOURCES and peak >= max(readings["tokens"] or 0, readings["start_tokens"] or 0):
        out.update(readings, source=raw["source"])
        compactions = _count(raw.get("compactions"), 0)
        if compactions is not None:
            out["compactions"] = compactions
        if made_of := _made_of(raw.get("made_of"), readings["tokens"]):
            out["made_of"] = made_of
    else:
        out["not_recorded_reason"] = _reason(raw.get("not_recorded_reason"))
    window = _count(raw.get("window_tokens"))
    if window is not None and raw.get("window_source") in WINDOW_SOURCES:
        out.update(window_tokens=window, window_source=raw["window_source"])
        if raw.get("window_changed") is True:
            out["window_changed"] = True
    else:
        out["window_not_recorded_reason"] = _reason(raw.get("window_not_recorded_reason"))
    return out


def percent_full(block: Mapping[str, Any]) -> int | None:
    """How full the window was at the last request, in whole percent; None unless both figures describe one window."""
    tokens, window = _count(block.get("tokens")), _count(block.get("window_tokens"))
    if tokens is None or window is None or tokens > window:
        return None
    return round(100 * tokens / window)


__all__ = ["MAX_TOKENS", "context_window_block", "percent_full"]
