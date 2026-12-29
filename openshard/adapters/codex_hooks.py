"""Codex hook payload translation for OpenShard capture (PR12).

Codex's structured hook system (``.codex/hooks.json`` / ``~/.codex``)
delivers a JSON document on stdin to a *command* hook, exactly the way
Claude Code's command hooks do, with the same top-level vocabulary
(``hook_event_name``, ``session_id``, ``cwd``, ``tool_name``,
``tool_input``, ``prompt``, ``source``) plus a few Codex-only fields
(``model``, ``turn_id``, ``permission_mode``). Codex has no HTTP hook
type, so every event runs ``openshard hooks codex``, whose whole job is to
hand the raw document to the local capture service
(``adapters/claude_capture_client.run_hook_via_service``) and exit. The
service calls :func:`extract_codex_payload` below on its blocking path and
everything after that -- reduction, queue, fold, receipt -- is the shared
code in ``adapters/claude_hooks.py``.

Field audit -- what is read, and on what authority
--------------------------------------------------
Confirmed by OpenAI's Codex hooks reference (``developers.openai.com/codex/hooks``):

* Events: ``SessionStart``, ``SessionEnd``, ``UserPromptSubmit``,
  ``Stop``, ``Interrupt``, ``PostToolUse`` are the ones OpenShard
  subscribes to. ``Interrupt`` (the user interrupted a turn) maps to the
  neutral ``Interrupt`` event: an activity fact, never a completion.
  Codex has **no** ``PostToolUseFailure``; ``PostToolUse`` also runs for
  shell commands that exit non-zero, so a Codex ``PostToolUse`` is never
  a success signal (``HookPayload.tool_success`` stays ``None``, and the
  fold records file tools as ``unknown`` with no hook-reported paths).
* Shared fields: ``session_id``, ``cwd``, ``hook_event_name``, ``model``
  (the active model slug, every event). ``turn_id`` and ``tool_use_id``
  tie a hook to the lines of Codex's own file (``adapters/codex_turn.py``);
  ``permission_mode`` is recorded as reported. A sub-agent's hook has an
  ``agent_id``, the parent's ``session_id`` and its own file, which is not used.
* ``PostToolUse``: ``tool_name`` is ``Bash`` for shell commands (the
  hook-facing name even when the underlying tool is ``exec_command`` /
  unified exec), ``apply_patch`` for file edits, or ``mcp__server__tool``.
  ``tool_input.command`` (a string) carries the shell command and, for
  ``apply_patch``, the patch envelope. Hook *matchers* accept ``Edit`` /
  ``Write`` as aliases for ``apply_patch``, but hook input still reports
  ``tool_name: "apply_patch"`` -- so no Edit/Write-with-``file_path`` tool
  exists in Codex hook input and none is parsed.
* ``SessionEnd``: ``reason`` (currently only ``"other"``); ``SessionStart``:
  ``source``. ``SessionEnd`` / ``Interrupt`` hooks default to a 1 s timeout
  (3 s maximum); ``async: true`` is supported on command hooks
  (``SessionEnd`` always runs synchronously).

Tolerated but unconfirmed shapes -- each can only *under*-report, never
add evidence:

* ``tool_input.command`` as an argv list (the shape of Codex's pre-hooks
  shell tool). Joined into the scrubbed command summary; nothing else.
* ``apply_patch`` text under ``tool_input.patch`` (seen in community hook
  templates as ``${tool_input.patch}``). Tried only after ``command``.
* ``prompt`` on ``UserPromptSubmit`` and ``stop_hook_active`` on ``Stop``
  are the Claude Code field names Codex's hook vocabulary mirrors; the
  former only feeds the scrubbed task excerpt, the latter is carried and
  never acted on.

``transcript_path`` is retained only as a transient locator. At fold time
OpenShard can read Codex's own cumulative ``token_count`` records from that
file after it proves the session id; transcript content and the path never
reach the Receipt. What is never read: ``tool_response``,
``last_assistant_message``, ``end_reason``, and every unknown key. An
``apply_patch`` document is read for its *file headers only* (``*** Add /
Update / Delete File:`` and ``*** Move to:``), to learn which repository
files Codex says it tried to change; the patch body is never looked at,
and those paths become the ``tool.invoked`` target (status ``unknown``),
never hook-reported file evidence. Token counts are not direct hook fields;
when ``transcript_path`` is readable, the runtime's cumulative token counter
can strengthen the same live Receipt. Otherwise usage stays Not recorded.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from openshard.adapters.capture_agents import AGENT_CODEX
from openshard.adapters.claude_hooks import (
    _SESSION_ID_RE,
    EVENT_INTERRUPT,
    EVENT_POST_TOOL_USE,
    EVENT_SESSION_END,
    EVENT_SESSION_START,
    EVENT_STOP,
    EVENT_USER_PROMPT_SUBMIT,
    TOOL_KIND_COMMAND,
    TOOL_KIND_FILE,
    TOOL_KIND_OTHER,
    USAGE_ELSEWHERE_REASON,
    HookPayload,
    _str_or_none,
)

# Codex hook events OpenShard subscribes to (see codex_hooks_install.HOOK_SPECS).
CODEX_HOOK_EVENTS: tuple[str, ...] = (
    EVENT_SESSION_START,
    EVENT_USER_PROMPT_SUBMIT,
    EVENT_POST_TOOL_USE,
    EVENT_STOP,
    EVENT_SESSION_END,
    EVENT_INTERRUPT,
)
_SUPPORTED: frozenset[str] = frozenset(CODEX_HOOK_EVENTS)

# Hook-facing tool names (documented): ``Bash`` for shell commands,
# ``apply_patch`` for file edits. Compared case-insensitively. Any other
# name (MCP tools, future tools) is recorded by name only.
COMMAND_TOOL_NAMES: frozenset[str] = frozenset({"bash"})
FILE_TOOL_NAMES: frozenset[str] = frozenset({"apply_patch"})
# Documented key for both the shell command and the apply_patch envelope,
# then the unconfirmed community-template key (see module docstring).
_PATCH_INPUT_KEYS: tuple[str, ...] = ("command", "patch")

_PATCH_HEADER_RE = re.compile(r"^\*\*\*\s+(Add|Update|Delete)\s+File:\s*(.+?)\s*$")
_PATCH_MOVE_RE = re.compile(r"^\*\*\*\s+Move\s+to:\s*(.+?)\s*$")
_MAX_PATCH_SCAN_LINES = 5_000
_MAX_PATCH_FILES = 20
# Set by the user-level hook for a session that works in several repositories, never by Codex:
# another repository's Receipt counts this session's tokens.
USAGE_ELSEWHERE_KEY = "openshard_usage_elsewhere"
# When a start or prompt delivered late was really seen (same hook, same reason).
OBSERVED_AT_KEY = "openshard_observed_at"


def parse_apply_patch_files(patch: object) -> list[tuple[str, str]]:
    """``(path, change_type)`` for every file header in an apply_patch document.

    Reads header lines only (``*** Add/Update/Delete File:``, plus the
    ``*** Move to:`` rename target), bounded in lines and files; the diff
    body is skipped. Never raises; a non-string yields ``[]``.
    """
    if not isinstance(patch, str) or "***" not in patch:
        return []
    files: list[tuple[str, str]] = []
    change_types = {"Add": "create", "Update": "update", "Delete": "delete"}
    for line in patch.splitlines()[:_MAX_PATCH_SCAN_LINES]:
        if len(files) >= _MAX_PATCH_FILES:
            break
        if not line.startswith("***"):
            continue
        match = _PATCH_HEADER_RE.match(line)
        if match:
            files.append((match.group(2), change_types[match.group(1)]))
            continue
        move = _PATCH_MOVE_RE.match(line)
        if move:
            files.append((move.group(1), "create"))
    return files


def _command_text(value: object) -> str | None:
    """A shell command from ``tool_input.command``: a string (documented) or an argv list (tolerated)."""
    if isinstance(value, str):
        return value or None
    if isinstance(value, list) and all(isinstance(p, str) for p in value):
        return " ".join(value) or None
    return None


def patch_files(tool_input: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``(path, change_type)`` for each file an ``apply_patch`` call names."""
    return next((files for key in _PATCH_INPUT_KEYS if (files := parse_apply_patch_files(tool_input.get(key)))), [])


def classify_codex_tool(tool_name: str | None) -> str:
    name = (tool_name or "").lower()
    if name in COMMAND_TOOL_NAMES:
        return TOOL_KIND_COMMAND
    if name in FILE_TOOL_NAMES:
        return TOOL_KIND_FILE
    return TOOL_KIND_OTHER


def _observed_at(value: object) -> str | None:
    """*value* when it is a past UTC stamp in the capture service's own form."""
    try:
        seen = datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None
    return str(value) if seen <= datetime.now(UTC) else None


def extract_codex_payload(data: Mapping[str, Any], *, event_override: str | None = None) -> HookPayload | None:
    """Pick the supported fields out of a decoded Codex hook document.

    Returns ``None`` for an event OpenShard does not subscribe to or when
    the document is not a Codex hook. Unknown keys are ignored. Never
    attaches a success signal: Codex documents no such thing.
    """
    event = data.get("hook_event_name")
    if not isinstance(event, str) or not event:
        event = event_override
    if not isinstance(event, str) or event not in _SUPPORTED:
        return None

    session_id = data.get("session_id")
    if not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id):
        session_id = None

    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}

    # A sub-agent's hook carries the parent's session id with its own turn and its own file.
    subagent = isinstance(data.get("agent_id"), str)
    attrs: dict[str, Any] = {k: v for k in ("turn_id", "tool_use_id") if (v := _str_or_none(data.get(k), 80))}
    if data.get(USAGE_ELSEWHERE_KEY) is True:
        attrs["usage_elsewhere"] = USAGE_ELSEWHERE_REASON
    if event in (EVENT_SESSION_START, EVENT_USER_PROMPT_SUBMIT) and (seen := _observed_at(data.get(OBSERVED_AT_KEY))):
        attrs["observed_at"] = seen
    if subagent:
        if event != EVENT_POST_TOOL_USE:
            return None  # only what it did is the turn's; a sub-agent never opens or ends one
        attrs["subagent"] = True

    payload = HookPayload(
        event=event,
        session_id=session_id,
        cwd=_str_or_none(data.get("cwd"), 1_000),
        source=_str_or_none(data.get("source"), 40),
        reason=_str_or_none(data.get("reason"), 40),
        prompt=_str_or_none(data.get("prompt")),
        stop_hook_active=bool(data.get("stop_hook_active")),
        agent=AGENT_CODEX,
        model_id=None if subagent else _str_or_none(data.get("model"), 200),  # the helper's own model is in its file
        tool_success=None,
        transcript_path=None if subagent else _str_or_none(data.get("transcript_path"), 2_000),
        permission_mode=_str_or_none(data.get("permission_mode"), 40),
        attrs=attrs,
    )
    if event == EVENT_POST_TOOL_USE:
        tool_name = _str_or_none(data.get("tool_name"), 80)
        payload.tool_name = tool_name
        kind = classify_codex_tool(tool_name)
        payload.tool_kind = kind
        if kind == TOOL_KIND_COMMAND:
            payload.command = _command_text(tool_input.get("command"))
        elif kind == TOOL_KIND_FILE:
            payload.file_paths = patch_files(tool_input) or payload.file_paths
    return payload
