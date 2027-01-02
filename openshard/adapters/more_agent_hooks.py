"""Hook payload translation for Goose, Deep Agents Code, Pi, Devin, Factory Droid and Muse Code.

Each of these agents runs a command at its own lifecycle events and passes one
JSON document on stdin. ``openshard hooks <agent>`` hands that document to the
local capture service, which calls the matching ``extract_*`` below; everything
after that is the shared code in ``adapters/claude_hooks.py``.

What was checked, and how
-------------------------
* **Goose** 1.64.0, **Deep Agents Code** (``dcode``) 0.1.88, **Pi** 1.12.0,
  **Factory Droid** 1.42.0 and **Muse Code** 1.5.5:
  the shapes read here are the ones the real programs sent in a session that
  wrote a file, ran a passing command and ran a failing one.
* **Devin**: observed in a cloud session with a plugin installed at startup.

Read here: the event, the session id, the working directory, the prompt (only
to derive the scrubbed, bounded task excerpt), the tool's name, one file path
or the command line, whether the tool failed, and a command's exit code. Pi
and Muse Code also report model, tokens and price for each reply. Command output, file
content and assistant text are not used as evidence. For Devin, only the exec
wrapper's exit metadata is read from the response string.

A command's exit code is the agent's own report, so a check outcome from it is
``agent_reported``, never verified. ``DENIED``-style events are not subscribed
and nothing here ever answers an agent with a decision.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import PureWindowsPath
from typing import Any

from openshard.adapters.capture_agents import (
    AGENT_DEEP_AGENTS,
    AGENT_DEVIN,
    AGENT_DROID,
    AGENT_GOOSE,
    AGENT_MUSE_CODE,
    AGENT_PI,
)
from openshard.adapters.claude_hooks import (
    _SESSION_ID_RE,
    EVENT_INTERRUPT,
    EVENT_POST_TOOL_USE,
    EVENT_POST_TOOL_USE_FAILURE,
    EVENT_SESSION_END,
    EVENT_SESSION_START,
    EVENT_STOP,
    EVENT_USER_PROMPT_SUBMIT,
    OUTCOME_NOT_COMPLETED,
    TOOL_KIND_COMMAND,
    TOOL_KIND_FILE,
    TOOL_KIND_OTHER,
    TOOL_KIND_READ,
    HookPayload,
    StatusPayload,
    _int_or_none,
    _number_or_none,
    _str_or_none,
)
from openshard.history.task_edges import ATTR_CHILD_ID

_DEVIN_EXEC_HEADER = re.compile(r"\AOutput from command in shell [a-f0-9]+:\r?\n")
_DEVIN_EXEC_EXIT = re.compile(r"\r?\n\r?\n\r?\nExit code: (-?[0-9]{1,10})\r?\n?\Z")

EVENT_MAP: dict[str, str] = {
    "SessionStart": EVENT_SESSION_START,
    "UserPromptSubmit": EVENT_USER_PROMPT_SUBMIT,
    "PostToolUse": EVENT_POST_TOOL_USE,
    "PostToolUseFailure": EVENT_POST_TOOL_USE_FAILURE,
    "Stop": EVENT_STOP,
    "SessionEnd": EVENT_SESSION_END,
}
# Goose runs a sub-agent as a session of its own and puts this line above its task.
_GOOSE_SUBAGENT_RE = re.compile(r"\ASubagent ID: \S+\s+")
PI_USAGE_EVENT = "Usage"
MUSE_USAGE_EVENT = "PostLLMCall"
PI_INTERRUPT_EVENT = "Interrupt"

# Lower-case tool name -> kind. A name not listed is recorded by name only.
_TOOL_KINDS: dict[str, str] = {
    "shell": TOOL_KIND_COMMAND, "bash": TOOL_KIND_COMMAND, "powershell": TOOL_KIND_COMMAND, "exec": TOOL_KIND_COMMAND,
    "write": TOOL_KIND_FILE, "edit": TOOL_KIND_FILE, "notebook_edit": TOOL_KIND_FILE,
    "read": TOOL_KIND_READ,
    # Factory Droid
    "execute": TOOL_KIND_COMMAND, "create": TOOL_KIND_FILE, "applypatch": TOOL_KIND_FILE,
    # Muse Code
    "write_file": TOOL_KIND_FILE, "edit_file": TOOL_KIND_FILE, "apply_patch": TOOL_KIND_FILE, "read_file": TOOL_KIND_READ,
}


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _exit_code(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _event(data: Mapping[str, Any], key: str, override: str | None) -> str | None:
    """The event the document names, else the one installed on the command line."""
    name = data.get(key)
    return name if isinstance(name, str) and name else override


def _base(data: Mapping[str, Any], agent: str, name: str, cwd: object) -> HookPayload:
    session_id = data.get("session_id")
    if not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id):
        session_id = None
    payload = HookPayload(
        event=EVENT_MAP[name], session_id=session_id, cwd=_str_or_none(cwd, 1_000), agent=agent, tool_success=None,
    )
    if name == "SessionStart":
        payload.source = _str_or_none(data.get("source"), 40) or "startup"
    elif name == "SessionEnd":
        payload.reason = _str_or_none(data.get("reason"), 40)
    return payload


def _tool(payload: HookPayload, data: Mapping[str, Any], *, succeeded: bool, exit_code: object) -> None:
    """Name, one path or the command line, and what the agent says happened."""
    payload.tool_name = _str_or_none(data.get("tool_name"), 80)
    kind = payload.tool_kind = _TOOL_KINDS.get((payload.tool_name or "").lower(), TOOL_KIND_OTHER)
    args = _mapping(data.get("tool_input"))
    path = _str_or_none(args.get("path"), 2_000) or _str_or_none(args.get("file_path"), 2_000)
    if kind == TOOL_KIND_COMMAND:
        payload.command = _str_or_none(args.get("command"), None)  # bounded when reduced, not cut here
        payload.command_exit_code = _exit_code(exit_code)
    elif kind == TOOL_KIND_FILE:
        payload.file_path = path
        payload.tool_success = True if succeeded else None
    elif kind == TOOL_KIND_READ:
        payload.read_path = path


def extract_goose_payload(data: Mapping[str, Any], *, event_override: str | None = None) -> HookPayload | None:
    """Goose: ``event``, ``working_dir``, ``message`` (the prompt), ``tool_output.structuredContent.exit_code``."""
    name = _event(data, "event", event_override)
    if name not in EVENT_MAP:
        return None
    # SessionEnd names no folder; the command that received it filled in ``cwd``.
    payload = _base(data, AGENT_GOOSE, name, data.get("working_dir") or data.get("cwd"))
    if name == "UserPromptSubmit":
        prompt = _str_or_none(data.get("message"))
        payload.prompt = _GOOSE_SUBAGENT_RE.sub("", prompt, count=1) if prompt else prompt
    elif name in ("PostToolUse", "PostToolUseFailure"):
        output = _mapping(data.get("tool_output"))
        _tool(payload, data, succeeded=name == "PostToolUse" and output.get("isError") is False,
              exit_code=_mapping(output.get("structuredContent")).get("exit_code"))
        child = _str_or_none(_mapping(output.get("_meta")).get("subagent_session_id"), 80)
        if child and payload.tool_name == "delegate":
            payload.attrs[ATTR_CHILD_ID] = child
    return payload


def extract_deep_agents_payload(data: Mapping[str, Any], *, event_override: str | None = None) -> HookPayload | None:
    """Deep Agents Code: Claude-shaped documents; the exit code is ``tool_response.artifact.exit_code``."""
    name = _event(data, "hook_event_name", event_override)
    if name not in EVENT_MAP:
        return None
    payload = _base(data, AGENT_DEEP_AGENTS, name, data.get("cwd"))
    if name == "SessionStart":
        payload.model_id = _str_or_none(data.get("model"), 200)
    elif name == "UserPromptSubmit":
        payload.prompt = _str_or_none(data.get("prompt"))
    elif name in ("PostToolUse", "PostToolUseFailure"):
        response = _mapping(data.get("tool_response"))
        _tool(payload, data, succeeded=name == "PostToolUse" and response.get("status") == "success",
              exit_code=_mapping(response.get("artifact")).get("exit_code"))
        # Its file tools refuse "C:/..." on Windows, so a path there comes without its drive.
        drive = PureWindowsPath(payload.cwd or "").drive
        if drive:
            payload.file_path, payload.read_path = (
                drive + p if p and p.startswith("/") and not p.startswith("//") else p
                for p in (payload.file_path, payload.read_path)
            )
    return payload


def extract_devin_payload(data: Mapping[str, Any], *, event_override: str | None = None) -> HookPayload | None:
    """Devin's tool success flag and shell exit status describe separate outcomes."""
    from openshard.adapters.codex_hooks import OBSERVED_AT_KEY, _observed_at
    from openshard.adapters.devin_cloud import UNPLACED_KEY, patch_paths, prompt_text

    name = _event(data, "hook_event_name", event_override)
    if name not in EVENT_MAP:
        return None
    payload = _base(data, AGENT_DEVIN, name, data.get("cwd"))
    if name in ("SessionStart", "UserPromptSubmit") and (seen := _observed_at(data.get(OBSERVED_AT_KEY))):
        payload.attrs["observed_at"] = seen
    if name == "Stop" and (unplaced := _exit_code(data.get(UNPLACED_KEY))):
        payload.attrs["unplaced_steps"] = unplaced
    if name == "UserPromptSubmit":
        payload.prompt = _str_or_none(prompt_text(data.get("prompt")))
    elif name in ("PostToolUse", "PostToolUseFailure"):
        response = _mapping(data.get("tool_response"))
        succeeded = name == "PostToolUse" and response.get("success") is True
        exit_code = None
        output = response.get("output")
        if succeeded and data.get("tool_name") == "exec" and isinstance(output, str) and _DEVIN_EXEC_HEADER.match(output):
            # Devin appends this line after stdout/stderr when a shell exits.
            # Backgrounded calls lack it. Ignore any summaries in the body.
            trailer = _DEVIN_EXEC_EXIT.search(output)
            if trailer is not None:
                exit_code = int(trailer[1])
        _tool(payload, data, succeeded=succeeded, exit_code=exit_code)
        if data.get("tool_name") == "apply_patch":
            payload.file_paths = patch_paths(_mapping(data.get("tool_input")))
        if response.get("success") is False:
            payload.tool_success = False
    return payload


def extract_pi_payload(
    data: Mapping[str, Any], *, event_override: str | None = None
) -> HookPayload | StatusPayload | None:
    """Pi: the small documents Openshard's own extension writes (``more_agent_hooks_install.PI_EXTENSION``)."""
    name = _event(data, "event", event_override)
    if name == PI_USAGE_EVENT:
        return _pi_usage(data)
    interrupted = name == PI_INTERRUPT_EVENT
    if interrupted:
        name = "Stop"
    if name not in EVENT_MAP:
        return None
    payload = _base(data, AGENT_PI, name, data.get("cwd"))
    payload.model_id = _str_or_none(data.get("model"), 200)
    payload.provider_id = _str_or_none(data.get("provider"), 80)
    if interrupted:
        payload.event = EVENT_INTERRUPT
    elif name == "UserPromptSubmit":
        payload.prompt = _str_or_none(data.get("prompt"))
        if data.get("while_busy") is True:
            payload.attrs["while_busy"] = True
    elif name in ("PostToolUse", "PostToolUseFailure"):
        _tool(payload, data, succeeded=name == "PostToolUse", exit_code=data.get("exit_code"))
    return payload


def _pi_usage(data: Mapping[str, Any]) -> StatusPayload | None:
    """One assistant reply's own counts and price. Pi's ``input`` leaves cached tokens out."""
    session_id, key = data.get("session_id"), _str_or_none(data.get("message_key"), 80)
    if not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id) or key is None:
        return None
    usage = _mapping(data.get("usage"))
    return StatusPayload(
        session_id=session_id, cwd=_str_or_none(data.get("cwd"), 1_000),
        model_id=_str_or_none(data.get("model"), 200), provider_id=_str_or_none(data.get("provider"), 80),
        cost_total_usd=_number_or_none(usage.get("cost")),
        tokens_input=_int_or_none(usage.get("input")), tokens_output=_int_or_none(usage.get("output")),
        tokens_cache_creation=_int_or_none(usage.get("cache_write")),
        tokens_cache_read=_int_or_none(usage.get("cache_read")),
        agent=AGENT_PI, usage_key=key,
    )


def extract_droid_payload(data: Mapping[str, Any], *, event_override: str | None = None) -> HookPayload | None:
    """Factory Droid: Claude-shaped documents. Failures come from ``adapters/droid.py``, which adds ``exit_code``."""
    from openshard.adapters.droid import exit_code

    name = _event(data, "hook_event_name", event_override)
    if name not in EVENT_MAP:
        return None
    payload = _base(data, AGENT_DROID, name, data.get("cwd"))
    payload.transcript_path = _str_or_none(data.get("transcript_path"), 2_000)
    if name == "UserPromptSubmit":
        payload.prompt = _str_or_none(data.get("prompt"))
    elif name == "PostToolUse":  # Droid runs it only for a tool that worked
        _tool(payload, data, succeeded=True, exit_code=exit_code(data.get("tool_response")))
    elif name == "PostToolUseFailure":
        _tool(payload, data, succeeded=False, exit_code=data.get("exit_code"))
        if payload.tool_kind == TOOL_KIND_COMMAND and payload.command_exit_code is None:
            payload.command_outcome = OUTCOME_NOT_COMPLETED  # refused, stopped or timed out: it has no result
    _patched_files(payload, data)
    return payload


def _patched_files(payload: HookPayload, data: Mapping[str, Any]) -> None:
    """The files an apply-patch tool names in its patch headers."""
    if payload.tool_kind == TOOL_KIND_FILE and payload.file_path is None:
        from openshard.adapters.codex_hooks import patch_files

        payload.file_paths = patch_files(_mapping(data.get("tool_input")))


def extract_muse_code_payload(
    data: Mapping[str, Any], *, event_override: str | None = None
) -> HookPayload | StatusPayload | None:
    """Muse Code: Claude-shaped documents, plus ``PostLLMCall`` with one model reply's token counts."""
    name = _event(data, "hook_event_name", event_override)
    if name == MUSE_USAGE_EVENT:
        return _muse_usage(data)
    if name not in EVENT_MAP:
        return None
    payload = _base(data, AGENT_MUSE_CODE, name, data.get("cwd"))
    payload.model_id = _muse_model(data)
    payload.provider_id = _str_or_none(data.get("model_provider"), 80)
    if name == "UserPromptSubmit":
        payload.prompt = _str_or_none(data.get("prompt"))
    elif name in ("PostToolUse", "PostToolUseFailure"):
        _tool(payload, data, succeeded=name == "PostToolUse",
              exit_code=_muse_exit_code(data.get("tool_response") if name == "PostToolUse" else data.get("error")))
        _patched_files(payload, data)
    return payload


def _muse_exit_code(result: object) -> object:
    """The exit code in a command's result, which arrives as JSON inside a string."""
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except (ValueError, RecursionError):
            return None  # a refused or unstarted command says so in plain words
    return _mapping(result).get("exit_code")


def _muse_model(data: Mapping[str, Any]) -> str | None:
    model = _str_or_none(data.get("model"), 200)
    return None if model == "unknown" else model


def _first_count(usage: Mapping[str, Any], *names: str) -> int | None:
    return next((n for name in names if (n := _int_or_none(usage.get(name))) is not None), None)


def _muse_usage(data: Mapping[str, Any]) -> StatusPayload | None:
    """One model reply's token counts.

    Cached tokens are inside the input count for some providers and beside it for
    others. Meta's own service counts them inside (seen with 1.5.5); for the rest only
    the reply's own total can say, and a reply without one is not counted.
    """
    session_id = data.get("session_id")
    key = _str_or_none(data.get("request_id"), 60) or _str_or_none(data.get("response_id"), 60)
    usage = _mapping(data.get("usage"))
    if not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id) or key is None or not usage:
        return None
    prompt, output = _first_count(usage, "input_tokens", "inputTokens"), _first_count(usage, "output_tokens", "outputTokens")
    cached = _first_count(usage, "cached_tokens", "cachedTokens", "cache_read_tokens", "cacheReadTokens",
                          "cache_read_input_tokens")
    if cached is None:
        cached = _first_count(_mapping(usage.get("input_tokens_details")), "cached_tokens")
    total = _first_count(usage, "total_tokens", "totalTokens")
    if prompt is None or output is None:
        return None
    inside = total == prompt + output or (total is None and data.get("model_provider") == "meta")
    if cached and inside and cached <= prompt:
        prompt -= cached
    elif cached and total != prompt + cached + output:
        return None
    return StatusPayload(
        session_id=session_id, cwd=_str_or_none(data.get("cwd"), 1_000), model_id=_muse_model(data),
        provider_id=_str_or_none(data.get("model_provider") or data.get("provider"), 80),
        tokens_input=prompt, tokens_output=output, tokens_cache_read=cached,
        agent=AGENT_MUSE_CODE, usage_key=f"{key}:{_exit_code(data.get('attempt')) or 0}",
    )


EXTRACTORS: dict[str, Callable[..., HookPayload | StatusPayload | None]] = {
    AGENT_GOOSE: extract_goose_payload,
    AGENT_DEEP_AGENTS: extract_deep_agents_payload,
    AGENT_PI: extract_pi_payload,
    AGENT_DEVIN: extract_devin_payload,
    AGENT_DROID: extract_droid_payload,
    AGENT_MUSE_CODE: extract_muse_code_payload,
}
