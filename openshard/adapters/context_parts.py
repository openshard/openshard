"""What filled the lead agent's context window, worked out from a Claude Code transcript.

Claude Code says how many tokens each request carried, not what they were. But
a request carries everything the one before it did, plus what was added in
between, and the transcript holds what was added: the reply, then tool results
and messages. So the growth from one request to the next is the size of those
additions, in the agent's own count.

* The reply's size is its own reported output tokens.
* When one kind of thing was added besides, the rest of the growth is its size.
* When several kinds were, the rest is shared by their length. Those tokens are
  also counted in ``split_by_size``, because the total is the agent's and the
  split is not. If the lengths can't explain the growth (a picture, or a result
  the transcript left out), it is ``other``.

What the first request already carried (instructions, tool list, rules, earlier
turns) is ``already_there`` and is not split. So it is after a summary, and
whenever a request carries less than the one before. ``already_there`` and the
parts therefore always add up to the last request's tokens.

Lengths are measured and dropped. No content is kept. Pure, never raises.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_FILES = ("Read", "NotebookRead", "Grep", "Glob", "LS", "Edit", "MultiEdit", "Write", "NotebookEdit")
_COMMANDS = ("Bash", "BashOutput", "PowerShell", "TaskOutput", "KillShell", "Monitor")
_KINDS = {**dict.fromkeys(_FILES, "files"), **dict.fromkeys(_COMMANDS, "commands"),
          **dict.fromkeys(("WebFetch", "WebSearch"), "web"), **dict.fromkeys(("Agent", "Task"), "helpers")}
# Real transcripts run at about two to four characters a token. Outside this, something else was added too.
_LEAST, _MOST = 1.2, 8.0
_MAX_OPEN_CALLS = 200


def _kind(tool: object) -> str:
    if not isinstance(tool, str):
        return "other"
    return _KINDS.get(tool) or ("connectors" if tool.startswith("mcp__") else "other")


def _length(content: object) -> int:
    """Characters of text in a message's or a tool result's content. A picture has none."""
    if isinstance(content, str):
        return len(content)
    if not isinstance(content, list):
        return 0
    return sum(len(b["text"]) if isinstance(b.get("text"), str) else _length(b.get("content"))
               for b in content if isinstance(b, Mapping))


def note_added(reading: dict, rec: Mapping[str, Any]) -> None:
    """One transcript line that is no reply: a tool's result, a message, or something the app attached."""
    gap: dict[str, int] = reading.setdefault("gap", {})
    message = rec.get("message")
    content = message.get("content") if isinstance(message, Mapping) else None
    if rec.get("type") != "user" or rec.get("isMeta") is True:
        gap["other"] = gap.get("other", 0)  # its length is not what the model is given
        return
    calls: dict[str, str] = reading.setdefault("calls", {})
    for block in content if isinstance(content, list) else [{"text": content}]:
        if not isinstance(block, Mapping):
            continue
        answered = block.get("type") == "tool_result"
        kind = calls.pop(str(block.get("tool_use_id")), "other") if answered else "messages"
        gap[kind] = gap.get(kind, 0) + _length([block])


def note_reply(reading: dict, rec: Mapping[str, Any], key: str, tokens: int, output: int) -> None:
    """One line of a reply whose request carried *tokens*. Every line of one reply has the same *key*."""
    message = rec.get("message")
    content = message.get("content") if isinstance(message, Mapping) else None
    calls: dict[str, str] = reading.setdefault("calls", {})
    for block in content if isinstance(content, list) else []:
        if isinstance(block, Mapping) and block.get("type") == "tool_use" and len(calls) < _MAX_OPEN_CALLS:
            calls[str(block.get("id"))] = _kind(block.get("name"))
    before = reading.get("before")
    if isinstance(before, dict) and before.get("key") == key:
        before["output"] = output  # a streamed reply's last line has its full size
        return
    gap = reading.pop("gap", {})
    grew = tokens - int(before["tokens"]) if isinstance(before, dict) else -1
    if grew < 0:  # the first request, the first after a summary, or one that carried less
        reading.update(already_there=tokens, added={}, split_by_size=0)
    else:
        assert isinstance(before, dict)
        _share(reading, grew, int(before["output"]), gap)
    reading["before"] = {"key": key, "tokens": tokens, "output": output}


def _share(reading: dict, grew: int, output: int, gap: Mapping[str, int]) -> None:
    added: dict[str, int] = reading.setdefault("added", {})

    def add(kind: str, count: int) -> None:
        if count > 0:
            added[kind] = added.get(kind, 0) + count

    add("replies", min(output, grew))
    rest = grew - min(output, grew)
    if rest <= 0:
        return
    sized = {k: n for k, n in gap.items() if n > 0}
    kinds = [k for k in gap if k != "other" or sized.get(k)]
    length = sum(sized.values())
    if len(kinds) == 1:
        add(kinds[0], rest)
    elif len(kinds) > 1 and _LEAST <= length / rest <= _MOST:
        left = rest
        for kind in sorted(sized, key=lambda k: sized[k])[:-1]:
            part = rest * sized[kind] // length
            add(kind, part)
            left -= part
        add(max(sized, key=lambda k: sized[k]), left)
        reading["split_by_size"] = int(reading.get("split_by_size") or 0) + rest
    else:
        add("other", rest)


def note_summary(reading: dict) -> None:
    """The conversation was summarised: what the next request carries is there to begin with."""
    for key in ("before", "gap", "calls"):
        reading.pop(key, None)


def made_of(reading: Mapping[str, Any]) -> dict[str, int] | None:
    """``{"already_there": n, "files": n, ...}``, adding up to the last request's tokens; None when it can't be told."""
    start, added = reading.get("already_there"), reading.get("added")
    if not isinstance(start, int) or not isinstance(added, Mapping):
        return None
    out = {"already_there": start, **{k: int(n) for k, n in sorted(added.items()) if int(n) > 0}}
    if sum(out.values()) != reading.get("last"):
        return None
    shared = int(reading.get("split_by_size") or 0)
    return {**out, **({"split_by_size": shared} if shared else {})}


def restored(block: Mapping[str, int] | None) -> dict[str, Any]:
    """*made_of*'s result as a reading again, for a buffer rebuilt from a stored record."""
    if not block:
        return {}
    parts = {k: n for k, n in block.items() if k not in ("already_there", "split_by_size")}
    return {"already_there": block["already_there"], "added": parts, "split_by_size": block.get("split_by_size", 0)}


__all__ = ["made_of", "note_added", "note_reply", "note_summary", "restored"]
