"""``capture.agent_control`` read back: what Openshard's control hook told an outside agent.

It says what the agent was told, never that Openshard controlled the run
(docs/agent-control.md). Shown locally; not synced to the Platform yet.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def agent_control_evidence(entry: Mapping[str, Any]) -> dict[str, Any] | None:
    capture = entry.get("capture")
    block = capture.get("agent_control") if isinstance(capture, Mapping) else None
    return dict(block) if isinstance(block, Mapping) else None


def summary_line(block: object) -> str | None:
    """``1 step refused · 2 sent to a person to approve`` for ``openshard last``; None when no rule applied."""
    if not isinstance(block, Mapping) or block.get("version") != 1:
        return None
    denied, asked = (n if isinstance(n, int) and n > 0 else 0 for n in (block.get("denied"), block.get("asked")))
    parts = [f"{denied} {'step' if denied == 1 else 'steps'} refused"] if denied else []
    if asked:
        parts.append(f"{asked} sent to a person to approve")
    return " · ".join(parts) or None


__all__ = ["agent_control_evidence", "summary_line"]
