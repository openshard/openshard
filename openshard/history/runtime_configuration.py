"""The run's own settings as the runtime reported them: effort and permission mode.

Moved out of ``history/receipt_evidence.py`` unchanged (it is re-exported
there); ``project_entry_evidence`` projects it as ``runtime_configuration``.
"""

from __future__ import annotations

from typing import Any

_APPROVAL_POLICIES = ("untrusted", "on-request", "on-failure", "granular", "never")
_SANDBOX_MODES = ("read-only", "workspace-write", "danger-full-access", "external-sandbox")
# Claude Code's hooks and Codex's name these alike.
_CLAUDE_PERMISSION_MODES = ("default", "acceptEdits", "plan", "auto", "bypassPermissions", "dontAsk")


def runtime_configuration_block(entry: dict) -> dict | None:
    """Effective settings explicitly reported by Claude hooks or Codex turn context, never requested env settings.

    ``effort`` is the effective effort level; ``permission_mode`` is the
    permission regime Claude Code or Codex reported running under (last seen) with
    every distinct mode in ``permission_modes_seen``, first-seen order. Both
    are the agent's own report (``agent_reported``): OpenShard observed them
    and enforced neither.
    """
    raw = entry.get("capture")
    capture: dict = raw if isinstance(raw, dict) else {}
    block: dict[str, Any] = {}
    level = capture.get("effort_level")
    codex = capture.get("effort_source") == "codex_transcript" or capture.get("permission_mode_source") == "codex_hook"
    if capture.get("effort_source") in ("claude_hook", "codex_transcript") and level in ("low", "medium", "high", "xhigh", "max"):
        block["effort"] = level
    mode = capture.get("permission_mode")
    if capture.get("permission_mode_source") in ("claude_hook", "codex_hook") and mode in _CLAUDE_PERMISSION_MODES:
        block["permission_mode"] = mode
        seen = capture.get("permission_modes_seen")
        block["permission_modes_seen"] = [
            m for m in (seen if isinstance(seen, list) else []) if m in _CLAUDE_PERMISSION_MODES
        ][:len(_CLAUDE_PERMISSION_MODES)] or [mode]
    setup = capture.get("codex_setup")
    if isinstance(setup, dict):
        codex = True
        block.update(_codex_setup(setup))
    if not block:
        return None
    # ``codex``: its hooks and its session file together. ``codex_transcript``: an effort level alone, as before.
    source = ("codex" if set(block) != {"effort"} else "codex_transcript") if codex else "claude_hook"
    block.update({"source": source, "evidence": "agent_reported"})
    return block


def _codex_setup(setup: dict) -> dict[str, Any]:
    """What Codex may do without asking, and what its sandbox lets a command reach. Only a value every turn shared."""
    out: dict[str, Any] = {}
    if setup.get("approval_policy") in _APPROVAL_POLICIES:
        out["approval_policy"] = setup["approval_policy"]
    if setup.get("sandbox_mode") in _SANDBOX_MODES:
        out["sandbox_mode"] = setup["sandbox_mode"]
    if isinstance(setup.get("network_access"), bool):
        out["network_access"] = setup["network_access"]
    return out


__all__ = ["runtime_configuration_block"]
