"""The ask a Claude cloud thread opened with, when the prompt hook never carried it.

A project thread can open with several queued messages: the project's context,
the person's message, then a status event. Claude Code takes them all into one
turn but fires ``UserPromptSubmit`` once, for the last of them, so the hooks
show a status event and no ask. The session's own transcript has every one of
those messages, before the agent's first reply.

``adopt`` reads them there, once, and records the ask as the prompt it was: it
names the task (the same scrubbed excerpt a hooked first prompt leaves) and is
the first prompt in the steering facts. A thread another agent opened carries
the title that agent gave it, which names the task better than the relayed note
or the messages quoted in it, so it is used when it is there. Without a readable transcript nothing
is recorded: the ask stays unknown.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_FLAG = "opening_ask_unseen"
_MAX_BYTES = 8 * 1024 * 1024  # the opening is at the very start of the file
_MAX_EARLY_SECONDS = 60.0  # the messages are written moments before the first hook

_RE_PERSON_WAKE = re.compile(r"<wake\s[^>]*>.*?<message\b[^>]*\bfrom=\"human\"", re.S)
_RE_RELAY = re.compile(r"<relay\s+from=\"[^\"]*\"")
# A thread no person's message started: this line is the title it was given.
_RE_TITLE = re.compile(
    r"<wake\s+reason=\"project-activity\"[^>]*>.*?"
    r"<message\b(?=[^>]*\bfrom=\"agent\")(?=[^>]*\brole=\"initiator\")[^>]*>(?P<title>[^<]*)</message\s*>", re.S)
_RE_CITED = re.compile(r"<cited\b[^>]*\bauthor=\"user\"")


def note_status_opening(buf: dict) -> None:
    """A status event arrived: when nothing was asked yet, the ask may be in the transcript only."""
    if (not buf.get("prompt_count") and not buf.get("task") and not buf.get("resumed_from_receipt_id")
            and not isinstance(buf.get("task_continued"), dict) and buf.get("start_source") != "resume"
            and buf.get("agent") in (None, "claude_code")):
        buf[_FLAG] = True


def adopt(buf: dict) -> None:
    """Record the opening ask from the transcript, once the agent's first reply shows it is complete. Never raises."""
    if buf.get(_FLAG) is not True:
        return
    try:
        if buf.get("prompt_count"):
            buf.pop(_FLAG)
            return
        from openshard.adapters.claude_transcript_usage import _valid_transcript_path

        path = _valid_transcript_path(buf.get("transcript_path"), buf.get("session_id"), agent="claude_code")
        rows = _opening_rows(Path(path)) if path else None
        if rows is None:
            return  # not readable, or no reply yet: a later fold looks again
        buf.pop(_FLAG)
        ask = _first_ask(rows, _time(buf.get("started_at")))
        if ask is not None:
            _record(buf, *ask)
    except Exception:
        pass


def _opening_rows(path: Path) -> list[Mapping[str, Any]] | None:
    """The user messages before the agent's first reply, or None while there is no reply."""
    rows: list[Mapping[str, Any]] = []
    try:
        with path.open("rb") as stream:
            for raw in stream.read(_MAX_BYTES).splitlines():
                try:
                    row = json.loads(raw)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(row, dict) or row.get("isSidechain") is True:
                    continue
                if row.get("type") == "assistant":
                    return rows
                if row.get("type") == "user":
                    rows.append(row)
    except OSError:
        return None
    return None


def _first_ask(rows: list[Mapping[str, Any]], started: datetime | None) -> tuple[str, str, str] | None:
    """``(name, text, time)`` of the message that asked for the work: a person's own, else one relayed to the
    agent. *name* is the text that names the task: the message, or the thread's title for a relayed one."""
    from openshard.adapters.claude_session_fidelity import prompt_source

    ranked: list[tuple[int, int, str, str]] = []
    title = None
    for i, row in enumerate(rows):
        message, at = row.get("message"), _time(row.get("timestamp"))
        text = _text(message.get("content")) if isinstance(message, Mapping) else ""
        if at is None or started is None or (started - at).total_seconds() > _MAX_EARLY_SECONDS:
            continue  # another Receipt's work, or a time that cannot be placed
        given = _RE_TITLE.match(text.strip())
        if given is not None:
            title = title or html.unescape(given.group("title")).strip()
            continue
        if not text.strip() or prompt_source(text) is not None:
            continue
        rank = _rank(text, meta=row.get("isMeta") is True)
        if rank is not None:
            ranked.append((rank, i, text, at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"))
    if not ranked:
        return None
    rank, _i, text, stamp = min(ranked)
    relay = _RE_RELAY.search(text) if rank else None
    # A relay can follow the project's context in one message. Who wrote the ask is read off the relay itself.
    text = text[relay.start():] if relay else text
    return (title or text) if relay else text, text, stamp


def _rank(text: str, *, meta: bool) -> int | None:
    """How directly a message carries the ask; None when it is only the harness's own context."""
    if _RE_PERSON_WAKE.search(text) or (not meta and not text.lstrip().startswith("<")):
        return 0
    if _RE_RELAY.search(text):
        return 1 if _RE_CITED.search(text) else 2
    return None


def _record(buf: dict, name: str, text: str, at: str) -> None:
    from openshard.adapters import steering
    from openshard.adapters.claude_hooks import sanitize_task_excerpt

    buf["prompt_count"] = 1
    buf["first_prompt_at"] = buf.get("first_prompt_at") or at
    buf["task"] = buf.get("task") or sanitize_task_excerpt(name)
    steering.note_opening_ask(buf, steering.prompt_facts(text), at)


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(b["text"] for b in content
                     if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))


def _time(stamp: object) -> datetime | None:
    if not isinstance(stamp, str):
        return None
    try:
        at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at.astimezone(UTC) if at.tzinfo is not None else None


__all__ = ["adopt", "note_status_opening"]
