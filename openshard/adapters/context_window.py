"""How full the agent's context window was while it did a Receipt's work.

The context window is everything the model is given with one request: its
instructions, tool list, files, messages and earlier results. An agent reports
how many tokens each request carried, so the fullness at that moment is that
count, exactly. Three readings are kept: the Receipt's first request, its last
and the fullest one.

Only the lead agent's requests count. A sub-agent has a window of its own.

What each agent reports, and where it is read:

* Claude Code: each request in its transcript; the window's size on its tool and
  ``Stop`` hooks (2.1.345 or later) or its status line;
* Codex: each request and the window's size in its session file. The size is
  the part Codex lets itself use, a little under the model's own limit;
* OpenCode, Pi and Goose: each request, but no size.

No agent says what the tokens were made of. Claude Code's transcript lets it be
worked out from how much each request grew (``adapters/context_parts.py``);
for the others it is not recorded. Whatever is missing carries a reason. Counts
only: no content is kept. Pure, never raises.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from openshard.adapters import context_parts
from openshard.adapters.capture_agents import (
    AGENT_CLAUDE_CODE,
    AGENT_CODEX,
    AGENT_DROID,
    AGENT_GOOSE,
    AGENT_GROK_BUILD,
    AGENT_HERMES,
    AGENT_MUSE_CODE,
    AGENT_OPENCODE,
    AGENT_PI,
)
from openshard.history.context_window import MAX_TOKENS, context_window_block

SIZE_ATTR = "context_window_size"  # on a hook's ``attrs``: the lead agent's window, as the hook reported it
_READING, _SIZE = "context_reading", "context_size"
_SOURCES = {AGENT_CLAUDE_CODE: "claude_transcript", AGENT_CODEX: "codex_session_file", AGENT_OPENCODE: "opencode_plugin",
            AGENT_PI: "pi_extension", AGENT_GOOSE: "goose_database"}
# Agents that report tokens, but not in a way that says how full the lead agent's window was.
_NOT_SEPARABLE = {AGENT_GROK_BUILD: "agent_reports_totals_only", AGENT_DROID: "agent_reports_totals_only",
                  AGENT_HERMES: "cached_tokens_not_separable", AGENT_MUSE_CODE: "subagent_requests_not_separable"}


def _tokens(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_TOKENS else None


def add_request(reading: dict, tokens: object, key: str | None = None) -> None:
    """Take one lead-agent request that carried *tokens* into *reading*. The same *key* again is the same request."""
    count = _tokens(tokens)
    if count is None:
        return
    if key is None or key != reading.get("key"):
        reading["requests"] = int(reading.get("requests") or 0) + 1
    if reading.get("requests") == 1:
        reading["start"] = count
    reading.update(last=count, peak=max(count, int(reading.get("peak") or 0)), key=key)


def note_transcript_request(state: dict, index: int, rec: Mapping[str, Any], mid: str, row: list) -> None:
    """One Claude Code reply (*row*: model, input, output, cache read, cache write, ...), when the lead agent wrote it.

    A state without ``context`` was begun by an older Openshard, which may have passed the first requests already.
    """
    if index == 0 and rec.get("isSidechain") is not True and isinstance(state.get("context"), dict):
        tokens = row[1] + row[3] + row[4]
        add_request(state["context"], tokens, mid)
        if _tokens(tokens) is not None:
            context_parts.note_reply(state["context"], rec, mid, tokens, row[2])


def note_transcript_addition(state: dict, rec: Mapping[str, Any]) -> None:
    """One lead-agent line that is no reply: what it holds goes into the next request."""
    if rec.get("isSidechain") is not True and isinstance(state.get("context"), dict):
        context_parts.note_added(state["context"], rec)


def note_compaction(state: dict, rec: Mapping[str, Any]) -> None:
    """One ``compact_boundary`` line: Claude Code summarised the conversation to make room."""
    if rec.get("subtype") == "compact_boundary" and isinstance(state.get("context"), dict):
        state["context"]["compactions"] = int(state["context"].get("compactions") or 0) + 1
        context_parts.note_summary(state["context"])


def note_message(buf: dict, agent: str, report: Any) -> None:
    """One reply reported on its own (OpenCode, Pi), whose input count leaves cached tokens out. Call before it is counted."""
    key, parts = report.usage_key, [report.tokens_input, report.tokens_cache_read, report.tokens_cache_creation]
    if agent not in (AGENT_OPENCODE, AGENT_PI) or any(not isinstance(n, int) or isinstance(n, bool) for n in parts):
        return
    reading = buf.setdefault(_READING, {})
    if key == reading.get("key") or key not in (buf.get("usage_by_key") or {}):  # an older reply sent again changes nothing
        add_request(reading, sum(n for n in parts if isinstance(n, int)), key)


def hook_size(data: Mapping[str, Any], attrs: dict[str, Any]) -> dict[str, Any]:
    """*attrs* with the window's size from a Claude Code hook. A sub-agent's hook describes the sub-agent's window."""
    window = data.get("context_window")
    size = _tokens(window.get("context_window_size")) if isinstance(window, Mapping) else None
    return {**attrs, SIZE_ATTR: size} if size is not None and not data.get("agent_id") else attrs


def note_size(buf: dict, size: object, source: str) -> bool:
    """Remember the window's size. True when it changed."""
    tokens = _tokens(size)
    before = buf.get(_SIZE) if isinstance(buf.get(_SIZE), dict) else None
    if tokens is None or (before and before.get("tokens") == tokens):
        return False
    buf[_SIZE] = {"tokens": tokens, "source": source, **({"changed": True} if before else {})}
    return True


def restored(capture: Mapping[str, Any]) -> dict[str, Any]:
    """The readings a stored record's ``capture`` holds, for a buffer rebuilt from it. Empty when none."""
    block = context_window_block({"capture": capture}) or {}
    out: dict[str, Any] = {}
    if "tokens" in block:
        out[_READING] = {"start": block["start_tokens"], "last": block["tokens"], "peak": block["peak_tokens"],
                         "requests": block["requests"],
                         **context_parts.restored(block.get("made_of")),
                         **({"compactions": block["compactions"]} if "compactions" in block else {})}
    if "window_tokens" in block:
        out[_SIZE] = {"tokens": block["window_tokens"], "source": block["window_source"],
                      **({"changed": True} if block.get("window_changed") else {})}
    return out


def stamp(buf: Mapping[str, Any], agent: str, usage: Mapping[str, Any] | None, no_tokens: str | None) -> dict[str, Any]:
    """``{"context_window": block}`` for the record's ``capture``: the readings, or why there are none."""
    kept = (usage or {}).get("context")
    found: Mapping[str, Any] = kept if isinstance(kept, Mapping) else {}
    reading = found if found.get("requests") else buf.get(_READING)
    reading = reading if isinstance(reading, Mapping) else {}
    raw_size = found.get(_SIZE) or buf.get(_SIZE)
    size: Mapping[str, Any] = raw_size if isinstance(raw_size, Mapping) else {}
    block: dict[str, Any] = {"version": 1}
    if reading.get("requests") and agent in _SOURCES:
        block.update(tokens=reading["last"], start_tokens=reading["start"], peak_tokens=reading["peak"],
                     requests=reading["requests"], source=_SOURCES[agent])
        if agent == AGENT_CLAUDE_CODE and (found is reading or "compactions" in reading):
            block["compactions"] = int(reading.get("compactions") or 0)
        if made_of := context_parts.made_of(reading):
            block["made_of"] = made_of
    else:
        block["not_recorded_reason"] = _NOT_SEPARABLE.get(agent) or no_tokens or (
            "requests_not_read_separately" if usage else "no_request_seen")
    if not size.get("tokens"):
        block["window_not_recorded_reason"] = (
            "window_size_not_seen" if agent in (AGENT_CLAUDE_CODE, AGENT_CODEX) else "agent_does_not_report_window_size")
    elif int(size["tokens"]) < int(reading.get("peak") or 0) and not size.get("changed"):
        block["window_not_recorded_reason"] = "window_size_smaller_than_use"  # the two do not describe one window
    else:
        block.update(window_tokens=size["tokens"], window_source=size["source"],
                     **({"window_changed": True} if size.get("changed") else {}))
    return {"context_window": block}


__all__ = ["SIZE_ATTR", "add_request", "hook_size", "note_compaction", "note_message", "note_size",
           "note_transcript_addition", "note_transcript_request", "restored", "stamp"]
