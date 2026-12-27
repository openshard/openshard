"""``tool_calls``: one line per tool call, read from the hook Events a record already holds.

Name, kind, a short target, when it ended, how long it took and how it ended.
Never arguments, file contents, a query, a URL or output: the target is a
repo-relative path, a program with its first subcommand, or an MCP
server/tool, and anything else stays out. The agent's own hooks reported
every call, so the block is ``agent_reported``.

Calls counted but not listed (Claude Code's reads keep no Event, and only
:data:`CAP` Events stay on a record) are in ``total`` and never drawn as calls.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from openshard.history.task_edges import MAX_CALL_MS, call_subagent

CAP = 200
_TOOL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/ -]{0,79}$")
_PROGRAM_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,40}(?: [a-z][a-z-]{0,20})?$")
_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z$")
_CONTROL_RE = re.compile(r"[\u0000-\u001f\u007f\u2028\u2029]")
_CLAUDE_SOURCE = "claude_code_hooks"
_KIND_BY_TOOL = {
    "read": "read", "read_file": "read", "edit": "edit", "multiedit": "edit", "notebookedit": "edit",
    "apply_patch": "edit", "write": "write", "write_file": "write", "grep": "search", "glob": "search",
    "ls": "search", "webfetch": "web", "websearch": "web", "task": "subagent", "agent": "subagent",
}


def _kind(tool: str, metadata: dict) -> str:
    if "command_kind" in metadata:
        return "shell"
    if tool.startswith("mcp__"):
        return "mcp"
    return _KIND_BY_TOOL.get(tool.lower(), "read" if metadata.get("access") == "read" else "other")


def _target(kind: str, tool: str, raw: object) -> str | None:
    if kind == "mcp":
        parts = tool.split("__", 2)
        return f"{parts[1]}/{parts[2]}"[:200] if len(parts) == 3 and parts[1] and parts[2] else None
    if not isinstance(raw, str) or not raw or len(raw) > 200 or _CONTROL_RE.search(raw):
        return None
    if kind == "shell":
        return raw if _PROGRAM_RE.match(raw) else None
    if kind not in ("read", "edit", "write"):
        return None
    if raw.startswith(("/", "\\", "~")) or re.match(r"^[A-Za-z]:", raw) or ".." in re.split(r"[\\/]", raw):
        return None
    return raw


def _status(event: dict, kind: str, metadata: dict) -> str:
    if metadata.get("not_completed") is True:
        return "interrupted"
    status = event.get("status")
    if status in ("passed", "failed"):
        return "ok" if status == "passed" else "failed"
    # Claude Code fires PostToolUse only after a tool succeeded. A shell call can
    # still return before its command ends, so that one stays unknown.
    if event.get("source") == _CLAUDE_SOURCE and metadata.get("hook") == "PostToolUse" and kind != "shell":
        return "ok"
    return "unknown"


def _started(ended: str, duration_ms: int) -> str:
    at = datetime.fromisoformat(ended.replace("Z", "+00:00")) - timedelta(milliseconds=duration_ms)
    return at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}Z"


def _call(event: object) -> dict[str, Any] | None:
    if not isinstance(event, dict) or event.get("event_type") != "tool.invoked":
        return None
    metadata = event.get("metadata")
    if not isinstance(metadata, dict) or not isinstance(metadata.get("hook"), str):
        return None
    name = metadata.get("tool")
    tool = name if isinstance(name, str) and _TOOL_RE.match(name) else "unknown"
    kind = _kind(tool, metadata)
    at = event.get("occurred_at")
    ended = at if isinstance(at, str) and _STAMP_RE.match(at) else None
    raw = metadata.get("duration_ms")
    duration = raw if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw <= MAX_CALL_MS else None
    return {
        "tool": tool, "kind": kind, "target": _target(kind, tool, event.get("target")),
        "started_at": _started(ended, duration) if ended and duration is not None else None,
        "ended_at": ended, "duration_ms": duration, "status": _status(event, kind, metadata),
        "subagent": call_subagent(metadata),
    }


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def tool_calls_block(entry: object) -> dict[str, Any] | None:
    """The block for one hook-captured record, or None when it lists no call."""
    if not isinstance(entry, dict) or not isinstance(entry.get("capture"), dict):
        return None
    capture, events = entry["capture"], entry.get("events")
    every = [c for c in map(_call, events if isinstance(events, list) else []) if c is not None]
    if not every:
        return None
    calls = every[:CAP]
    total = max(_count(capture.get("tool_call_count")), len(every))
    kinds, statuses = Counter(c["kind"] for c in calls), Counter(c["status"] for c in calls)
    rest = total - len(calls)
    unlisted_failed = min(rest, max(0, _count(capture.get("tool_failure_count")) - statuses["failed"]))
    if unlisted_failed:
        statuses["failed"] += unlisted_failed
    if rest - unlisted_failed:
        statuses["unknown"] += rest - unlisted_failed
    unlisted_reads = min(rest, _count(capture.get("read_call_count")))
    missing = {key: "agent_reports_completion_only" for key in ("started_at", "duration_ms")
               if any(c[key] is None for c in calls)}
    return {
        "calls": calls, "total": total, "listed": len(calls), "cap": CAP, "truncated": rest > 0,
        "by_kind": dict(kinds + Counter({"read": unlisted_reads})), "by_status": dict(+statuses),
        "unlisted_by_kind": {"read": unlisted_reads} if unlisted_reads else {},
        "source": "hook", "evidence": "agent_reported",
        "timing_source": "agent_reported" if any(c["duration_ms"] is not None for c in calls) else None,
        "not_recorded": missing,
    }


__all__ = ["CAP", "tool_calls_block"]
