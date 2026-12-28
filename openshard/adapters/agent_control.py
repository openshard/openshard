"""``openshard control hook <agent>``: the organisation's rules, applied before Claude Code or Codex acts.

Capture only observes. This hook is separate and opt-in (``openshard control
install claude`` or ``codex``): it answers the agent's ``PreToolUse`` with
``deny`` or ``ask`` when an organisation rule applies, and with nothing
otherwise. It never answers ``allow``, which would skip the agent's own prompt.
Codex cannot be answered ``ask`` (it ignores the answer and runs the step), so
for Codex everything that needs a person is refused, with the reason. When the
rules can't be read at all, every step is refused, for both agents.

Each answer is one line in ``.openshard/control/`` and becomes
``capture.agent_control`` on the Receipt. The block says what Openshard told
the agent, not what the agent then did. It is kept apart from
``policy_decisions``, which only runs Openshard itself controlled may carry
(``history.shard.OPENSHARD_CONTROL_KEYS``).

Limits: a settings file the agent can edit can be edited by the agent. Only
the agent's managed settings, set by an administrator, make a hook
impossible to remove. See docs/agent-control.md.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

from openshard.adapters.agent_control_log import record
from openshard.policy.agent_gate import TIME_LIMIT, evaluate_tool_call, repository_of
from openshard.policy.agent_policy import current_policy
from openshard.policy.command_execution import ACTION_COMMAND_EXEC
from openshard.policy.decision import PolicyDecision, make_ask, make_deny
from openshard.policy.file_mutation import ACTION_FILE_WRITE
from openshard.sync.policies import (
    OrganisationPolicyState,
    PolicyUnavailable,
    organisation_permissions,
)

UNAVAILABLE_REASON = ("your organisation's rules could not be read, so every edit and command here is stopped. "
                      "The user needs to fix this: `openshard control status` in their own terminal says how")


def decide(
    payload: Mapping[str, Any], env: Mapping[str, str], deadline: float | None = None,
) -> tuple[PolicyDecision | None, OrganisationPolicyState | None]:
    """The answer for one ``PreToolUse`` payload; ``(None, ...)`` when no rule applies."""
    cwd = Path(str(payload.get("cwd") or env.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    try:
        state = current_policy(env)
    except PolicyUnavailable:
        return make_deny("policy_check", None, UNAVAILABLE_REASON, source="organisation_policy", severity="high"), None
    rules = organisation_permissions(state)
    return evaluate_tool_call(payload.get("tool_name"), payload.get("tool_input"), cwd, rules, deadline), state


def _rule(decision: PolicyDecision) -> str:
    """Which kind of rule was met, as a fixed code (``history.agent_control.RULES``)."""
    if decision.action == ACTION_COMMAND_EXEC:
        return "blocked_command" if decision.decision == "deny" else "unclear_command"
    if decision.action == ACTION_FILE_WRITE:
        return "blocked_file" if decision.decision == "deny" else "file_needs_approval"
    return "rules_not_read"


def _refusal(ask: PolicyDecision) -> PolicyDecision:
    """An ``ask`` as Codex can be told it: refused, saying a person has to decide."""
    reason = f"{ask.reason}. Codex can't pause here to ask a person, so Openshard refused it"
    return make_deny(ask.action, ask.resource, reason, source=ask.source, severity="medium")


def run_hook(stdin: TextIO, stdout: TextIO, env: Mapping[str, str] | None = None, *, agent: str = "claude") -> None:
    """Answer one hook call. A payload this cannot read, or a fault here, goes to a person rather than passing."""
    deadline = time.monotonic() + TIME_LIMIT  # one clock, so reading the rules counts too
    env = os.environ if env is None else env
    state = None
    payload: dict[str, Any] = {}
    try:
        raw = json.loads(stdin.read())
        payload = raw if isinstance(raw, dict) else {}
        if payload.get("hook_event_name") != "PreToolUse":
            return
        decision, state = decide(payload, env, deadline)
    except Exception as exc:
        decision = make_ask("policy_check", None, f"Openshard could not check this ({type(exc).__name__})",
                            source="organisation_policy")
    if decision is None:
        return
    rule = _rule(decision)
    if agent == "codex" and decision.decision == "ask":
        decision = _refusal(decision)
    stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": decision.decision,
        "permissionDecisionReason": f"Openshard: {decision.reason}.",
    }}) + "\n")
    session_id, cwd = payload.get("session_id"), payload.get("cwd")
    if isinstance(session_id, str) and isinstance(cwd, str) and not payload.get("review_only"):
        # Codex reports the command's own folder as cwd, but runs this hook in the session's.
        project = Path(env.get("CLAUDE_PROJECT_DIR") or (os.getcwd() if agent == "codex" else cwd))
        record(repository_of(project / "_") or project, session_id, {
            "at": decision.created_at, "decision": decision.decision, "action": decision.action, "rule": rule,
            "reason": decision.reason, "policy_version": state.version if state else None,
            "policy_source": state.source if state else "unavailable",
        })


__all__ = ["decide", "run_hook"]
