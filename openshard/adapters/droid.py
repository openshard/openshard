"""What Factory's Droid leaves out of its hooks, read from its own session files.

Checked against Droid 1.42.0. Its hooks look like Claude Code's, with two gaps:

* A tool that fails fires no hook at all. The result is in the session's
  transcript (``~/.factory/sessions/<folder>/<session>.jsonl``) before the next
  hook runs, so that hook reports it. A command's exit code is the last line
  Droid adds to the output; nothing else in the output is kept.
* No hook names a model or a token count. ``<session>.settings.json``, beside
  the transcript, holds both as running totals for the whole session.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from openshard.adapters.capture_agents import AGENT_DROID

_TAIL_BYTES = 4 * 1024 * 1024
_REPORT_AT = frozenset({"PostToolUse", "Stop"})
# The hooks Openshard installs that can follow a tool. Another hook's entry must not end the search.
_OURS = frozenset({"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"})
_EXIT_RE = re.compile(r"\[Process exited with code (-?\d{1,10})\]\s*\Z")
_CLAIMS_KEPT_SECONDS = 86_400


def exit_code(output: object) -> int | None:
    """The code on the line Droid itself ends a command's output with."""
    found = _EXIT_RE.search(output[-200:]) if isinstance(output, str) else None
    return int(found.group(1)) if found else None


def transcript(raw: object, session_id: object) -> Path | None:
    """This session's own transcript under Droid's session folder, else None. Never raises."""
    from openshard.adapters.steering_logs import valid_log_path

    path = valid_log_path(AGENT_DROID, raw, session_id)
    return Path(path) if path else None


def _entries(path: Path) -> list[dict]:
    """The newest entries of a transcript, oldest first. A line cut off by the limit is skipped."""
    with path.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(size - _TAIL_BYTES, 0))
        lines = handle.read(_TAIL_BYTES).split(b"\n")
    found = []
    for line in lines:
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict) and isinstance(entry.get("message"), dict):
            found.append(entry)
    return found


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return "\n".join(p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str))


def missed_failures(document: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """``(tool call id, document)`` for each tool that failed since the last hook Openshard ran."""
    if document.get("hook_event_name") not in _REPORT_AT:
        return []
    path = transcript(document.get("transcript_path"), document.get("session_id"))
    if path is None or not path.is_file():
        return []
    calls: dict[str, dict] = {}
    failed: list[tuple[str, int | None]] = []
    for entry in _entries(path):
        message = entry["message"]
        if message.get("hookEventName") in _OURS:
            failed = []
        content = message.get("content")
        for part in content if isinstance(content, list) else ():
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_use" and isinstance(part.get("id"), str):
                calls[part["id"]] = part
            elif part.get("type") == "tool_result" and part.get("is_error") is True:
                failed.append((str(part.get("tool_use_id")), exit_code(_text(part.get("content")))))
    kept = {k: document.get(k) for k in ("session_id", "transcript_path", "cwd", "permission_mode")}
    return [
        (call_id, {**kept, "hook_event_name": "PostToolUseFailure", "tool_name": calls[call_id].get("name"),
                   "tool_input": calls[call_id].get("input"), "exit_code": code})
        for call_id, code in failed if call_id in calls
    ]


def _claim(folder: Path, session_id: object, call_id: str) -> bool:
    """True for the first hook to report this call: two hooks that end together both see it."""
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(f"{session_id}\0{call_id}".encode()).hexdigest()[:32]
    try:
        os.close(os.open(folder / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        return False
    old = time.time() - _CLAIMS_KEPT_SECONDS
    for path in folder.iterdir():
        try:
            if path.stat().st_mtime < old:
                path.unlink()
        except OSError:
            continue  # another hook is tidying the same file
    return True


def with_missed_failures(raw: bytes, home: str) -> list[bytes]:
    """The documents to record for one Droid hook: failures it never reported, then its own."""
    try:
        document = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return [raw]
    if not isinstance(document, dict):
        return [raw]
    folder = Path(home) / "droid-reported"
    missed = [doc for call_id, doc in missed_failures(document) if _claim(folder, document.get("session_id"), call_id)]
    return [*(json.dumps(doc).encode("utf-8") for doc in missed), raw]


def first_reply_at(path: Path) -> str | None:
    """When the session's first model reply was written."""
    with path.open("rb") as handle:
        for line in handle:
            if b'"assistant"' not in line:
                continue
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            if isinstance(message, dict) and message.get("role") == "assistant":
                at = entry.get("timestamp")
                return at if isinstance(at, str) else None
    return None


__all__ = ["exit_code", "first_reply_at", "missed_failures", "transcript", "with_missed_failures"]
