"""Where a turn's transcript usage starts when its Receipt opened after its first reply.

A turn's Receipt normally opens at the prompt, before the agent replies. It opens
late when the first hook capture sees is a finished tool call: a cloud session
that slept and came back (capture starts again while the agent already works), or a
turn the agent opens without a prompt. The reply that asked for that call is then
older than the Receipt, and its tokens were counted nowhere.

The transcript says where the running turn began: this walks back from the
Receipt's start to the prompt, or to the end of the turn before. Only replies
that asked for a tool in that stretch move the start, and never past
``FLOOR_KEY``, where the previous Receipt's usage ended. Whenever that is not
certain the start stays where it was: a reply is never counted twice.
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

FLOOR_KEY = "usage_floor"  # no usage before this belongs to the Receipt
_OPENS_KEY = "usage_opens_at"  # the answer, kept once it can no longer change ("" = the Receipt's own start)
_BLOCK_BYTES = 256 * 1024
_MAX_BYTES = 32 * 1024 * 1024  # walked back at most; further than that the start stays as it was
_TURN_OVER = frozenset({"stop_hook_summary", "turn_duration"})


def set_floor(buf: dict, previous: Mapping[str, Any], end_of_second: Any) -> None:
    """The next turn's usage starts after the previous Receipt's *Stop*.

    A Receipt that ended any other way (idle sweep, a killed session) may have
    counted replies up to when it was written: this one then starts at its own start.
    """
    stop = previous.get("turn_sealed_at") or previous.get("last_turn_completed_at")
    at_stop = isinstance(stop, str) and (previous.get("turn_sealed_at") or stop == previous.get("last_activity_at"))
    buf[FLOOR_KEY] = (end_of_second(stop) if at_stop else None) or buf.get("started_at")


def opens_at(buf: dict) -> str | None:
    """When the running turn's first uncounted reply was written, or None to use the Receipt's own start."""
    known = buf.get(_OPENS_KEY)
    if isinstance(known, str):
        return known or None
    started, raw = buf.get("started_at"), buf.get("transcript_path")
    began = _parse(started)
    if buf.get("receipt_scope") != "turn" or began is None or not isinstance(raw, str):
        return None
    floor = buf.get(FLOOR_KEY)
    if isinstance(floor, str) and floor >= str(started):
        return None
    try:
        with Path(raw).open("rb") as stream:
            first, settled = _first_reply(stream, began)
    except OSError:
        return None
    found = None
    if first is not None and first < began:
        found = first.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
        if isinstance(floor, str):
            found = max(found, floor)
    if settled:
        buf[_OPENS_KEY] = found or ""
    return found


def _first_reply(stream: BinaryIO, began: datetime) -> tuple[datetime | None, bool]:
    """``(first tool-calling reply of the turn running at *began*, whether later lines can't change that)``."""
    first, settled = None, False
    for line in _lines_backwards(stream):
        try:
            record = json.loads(line)
        except ValueError:
            continue  # still being written
        if not isinstance(record, dict) or record.get("isSidechain") is True:
            continue
        at = _parse(record.get("timestamp"))
        if at is None:
            continue
        # Hook times are whole seconds: a prompt written later in that second opened this Receipt.
        if at.replace(microsecond=0) > began:
            settled = True
            continue
        if _starts_turn(record):
            return first, settled
        if _asked_for_tool(record):
            first = at if first is None else min(first, at)
    return None, settled  # where the turn began was not found: claim nothing


def _starts_turn(record: dict) -> bool:
    """True for a prompt, or for what Claude Code writes when the turn before it ended."""
    kind = record.get("type")
    if kind == "system":
        return record.get("subtype") in _TURN_OVER
    message = record.get("message")
    message = message if isinstance(message, dict) else {}
    if kind == "assistant":
        return message.get("stop_reason") == "end_turn"
    if kind != "user" or record.get("isCompactSummary") is True:
        return False
    content = message.get("content")
    if isinstance(content, str):
        return True
    return record.get("isMeta") is not True and "tool_result" not in _block_types(content)


def _asked_for_tool(record: dict) -> bool:
    message = record.get("message")
    if record.get("type") != "assistant" or not isinstance(message, dict):
        return False
    return message.get("stop_reason") == "tool_use" or "tool_use" in _block_types(message.get("content"))


def _block_types(content: object) -> set[object]:
    return {block.get("type") for block in content if isinstance(block, dict)} if isinstance(content, list) else set()


def _lines_backwards(stream: BinaryIO) -> Iterator[bytes]:
    """The complete lines of *stream*, last first, for at most ``_MAX_BYTES``."""
    position = stream.seek(0, os.SEEK_END)
    stop = max(0, position - _MAX_BYTES)
    held: list[bytes] = []  # pieces of the line that began before the last block read, last piece first
    while position > stop:
        size = min(_BLOCK_BYTES, position - stop)
        position -= size
        stream.seek(position)
        head, *rest = stream.read(size).split(b"\n")
        if rest:
            yield rest[-1] + b"".join(reversed(held))
            yield from reversed(rest[:-1])
            held = []
        held.append(head)
    if position == 0:
        yield b"".join(reversed(held))


def _parse(stamp: object) -> datetime | None:
    if not isinstance(stamp, str):
        return None
    try:
        at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)
