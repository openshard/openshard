"""Shared onboarding choice constants.

Pure data, read by openshard/cli/ui/onboarding.py.

Each tuple is (label, value, note, is_planned).
"""
from __future__ import annotations

USER_TYPE_CHOICES: list[tuple[str, str, str, bool]] = [
    ("I'm a Human", "human", "", False),
    ("I'm an AI Agent", "agent", "", False),
    ("Just exploring / demo", "demo", "", False),
]

EXECUTOR_CHOICES: list[tuple[str, str, str, bool]] = [
    ("Connect an installed CLI agent", "cli_agent",
     "Use Claude Code CLI, Codex CLI, OpenCode, etc. if already installed.", False),
    ("Review output from another tool", "review",
     "Use this if you work in Claude.ai, Claude Desktop, Grok Build, VS Code, or another tool.", False),
    ("Agent / CI setup", "agent_ci",
     "Machine-readable setup for agents, scripts, and automation.", False),
    ("Demo mode", "demo",
     "Try Openshard receipts without connecting an agent.", False),
]

# Legacy executor values written by older configs. Kept so summaries and JSON
# render them safely without migrating or rewriting existing config files.
LEGACY_EXECUTOR_LABELS: dict[str, str] = {
    "native": "Openshard Native",
    "claude_code": "Claude Code",
    "codex": "Codex / OpenAI",
    "opencode": "OpenCode",
    "goose": "Goose",
    "antigravity": "Antigravity CLI",
    "other": "Other",
}

LOCAL_FIRST_NOTICE = (
    "Openshard is local-first.\n\n"
    "  Your receipts stay on this machine by default.\n"
    ""
    "  Your code, prompts, file names, repository names and receipt contents\n"
    "  are never sent anywhere, and your runs are never used for training.\n\n"
    "  Help improve Openshard: on. Openshard shares privacy-safe usage and\n"
    "  reliability data (counts, versions, timings, errors by category) to\n"
    "  improve the product. Richer development data stays off.\n"
    "  Turn it off any time:  openshard telemetry off\n"
    "  Details: docs/telemetry.md"
)

def telemetry_summary_line() -> str:
    """The finish screen's telemetry line, reflecting the effective state right now.

    "On" only when events would actually be sent; otherwise the reason it
    is off (a preference, a kill-switch, CI, or a repository config). Never
    raises: if telemetry cannot be inspected the line says so.
    """
    try:
        from openshard.telemetry.client import status

        doc = status()
    except Exception:
        return "Off (unavailable)"
    if doc.get("enabled"):
        return "Basic product telemetry - On (openshard telemetry off to disable)"
    return f"Off ({doc.get('reason', 'off')})"


NEXT_COMMANDS = (
    "  openshard demo shard\n"
    "  openshard env\n"
    "  openshard setup\n"
    "  openshard last --more"
)
