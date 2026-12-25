"""``capture.agent_control`` read back: what Openshard's control hook told an outside agent.

It says what the agent was told, never that Openshard controlled the run
(docs/agent-control.md). Only counts and fixed codes are synced (``sync_block``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

RULES = ("blocked_command", "unclear_command", "blocked_file", "file_needs_approval", "rules_not_read")
HOOKS = ("claude_code_pretooluse_hook", "codex_pretooluse_hook")


def agent_control_evidence(entry: Mapping[str, Any]) -> dict[str, Any] | None:
    capture = entry.get("capture")
    block = capture.get("agent_control") if isinstance(capture, Mapping) else None
    return dict(block) if isinstance(block, Mapping) else None


def sync_block(block: object) -> dict[str, Any] | None:
    """What the Platform is sent: counts, which rules were met and the policy version. Never a reason or a path.

    The rows come from a file the agent can write, so anything but a known code is left out.
    """
    if not isinstance(block, Mapping) or block.get("version") != 1 or block.get("enforced_by") not in HOOKS:
        return None
    denied, asked = block.get("denied"), block.get("asked")
    if not isinstance(denied, int) or not isinstance(asked, int) or denied < 0 or asked < 0 or not denied + asked:
        return None
    rows = [r for r in block.get("decisions") or [] if isinstance(r, Mapping)]
    versions = [v for r in rows if isinstance(v := r.get("policy_version"), int) and v > 0]
    rules = Counter(r["rule"] for r in rows if r.get("rule") in RULES)
    return {"version": 1, "enforced_by": block["enforced_by"], "denied": denied, "asked": asked,
            "rules": dict(rules), "policy_version": versions[-1] if versions else None}


def summary_line(block: object) -> str | None:
    """``1 step refused · 2 sent to a person to approve`` for ``openshard last``; None when no rule applied."""
    if not isinstance(block, Mapping) or block.get("version") != 1:
        return None
    denied, asked = (n if isinstance(n, int) and n > 0 else 0 for n in (block.get("denied"), block.get("asked")))
    parts = [f"{denied} {'step' if denied == 1 else 'steps'} refused"] if denied else []
    if asked:
        parts.append(f"{asked} sent to a person to approve")
    return " · ".join(parts) or None


__all__ = ["HOOKS", "RULES", "agent_control_evidence", "summary_line", "sync_block"]
