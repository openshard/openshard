"""``openshard control hook claude``: the organisation's rules, applied before Claude Code acts.

Capture only observes. This hook is separate and opt-in (``openshard control
install claude``): it answers Claude Code's ``PreToolUse`` with ``deny`` or
``ask`` when an organisation rule applies, and with nothing otherwise. It never
answers ``allow``, which would skip Claude Code's own permission prompt.

Each answer is one line in ``.openshard/claude_sessions/control/`` and becomes
``capture.agent_control`` on the Receipt. The block says what Openshard told
Claude Code, not what Claude Code then did. It is kept apart from
``policy_decisions``, which only runs Openshard itself controlled may carry
(``history.shard.OPENSHARD_CONTROL_KEYS``).

Limits: a settings file the agent can edit can be edited by the agent. Only
Claude Code's managed settings, set by an administrator, make a hook
impossible to remove. See docs/agent-control.md.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

from openshard.adapters.agent_control_log import record
from openshard.policy.agent_gate import evaluate_tool_call, repository_of
from openshard.policy.agent_policy import current_policy
from openshard.policy.decision import PolicyDecision, make_ask
from openshard.sync.policies import (
    OrganisationPolicyState,
    PolicyUnavailable,
    organisation_permissions,
)

UNAVAILABLE_REASON = "your organisation's rules could not be read, so Openshard can't check this"


def decide(payload: Mapping[str, Any], env: Mapping[str, str]) -> tuple[PolicyDecision | None, OrganisationPolicyState | None]:
    """The answer for one ``PreToolUse`` payload; ``(None, ...)`` when no rule applies."""
    cwd = Path(str(payload.get("cwd") or env.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    try:
        state = current_policy(env)
    except PolicyUnavailable:
        return make_ask("policy_check", None, UNAVAILABLE_REASON, source="organisation_policy"), None
    rules = organisation_permissions(state)
    return evaluate_tool_call(payload.get("tool_name"), payload.get("tool_input"), cwd, rules), state


def run_hook(stdin: TextIO, stdout: TextIO, env: Mapping[str, str] | None = None) -> None:
    """Answer one hook call. A payload this cannot read, or a fault here, asks the person rather than passing."""
    env = os.environ if env is None else env
    state = None
    payload: dict[str, Any] = {}
    try:
        raw = json.loads(stdin.read())
        payload = raw if isinstance(raw, dict) else {}
        if payload.get("hook_event_name") != "PreToolUse":
            return
        decision, state = decide(payload, env)
    except Exception as exc:
        decision = make_ask("policy_check", None, f"Openshard could not check this ({type(exc).__name__})",
                            source="organisation_policy")
    if decision is None:
        return
    stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": decision.decision,
        "permissionDecisionReason": f"Openshard: {decision.reason}.",
    }}) + "\n")
    session_id, cwd = payload.get("session_id"), payload.get("cwd")
    if isinstance(session_id, str) and isinstance(cwd, str):
        project = Path(env.get("CLAUDE_PROJECT_DIR") or cwd)
        record(repository_of(project / "_") or project, session_id, {
            "at": decision.created_at, "decision": decision.decision, "action": decision.action,
            "reason": decision.reason, "policy_version": state.version if state else None,
            "policy_source": state.source if state else "unavailable",
        })


__all__ = ["decide", "run_hook"]
