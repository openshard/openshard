"""``openshard control``: apply the organisation's rules to Claude Code or Codex before they act."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import NamedTuple

import click


class _Agent(NamedTuple):
    name: str
    settings: str
    matcher: str

    @property
    def key(self) -> str:
        return "claude" if self.name == "Claude Code" else "codex"

    @property
    def command(self) -> str:
        return f"openshard control hook {self.key}"


# onFailure: a hook that cannot start or times out stops the step instead of letting it through.
# Claude Code reads it from 2.1.295; older versions ignore it.
_ON_FAILURE = {"onFailure": "block"}

AGENTS = {a.key: a for a in (
    _Agent("Claude Code", ".claude/settings.local.json", "Bash|PowerShell|Monitor|Edit|Write|MultiEdit|NotebookEdit"),
    _Agent("Codex", ".codex/hooks.json", "Bash|apply_patch"),
)}


def _root() -> Path:
    from openshard.util.git import run_git

    top = run_git(Path.cwd(), ["rev-parse", "--show-toplevel"])
    return Path(top.strip()) if top and top.strip() else Path.cwd()


def _is_ours(hook: object, agent: _Agent) -> bool:
    return isinstance(hook, dict) and hook.get("command") == agent.command


def configure(root: Path, key: str = "claude", *, remove: bool = False) -> bool:
    """Add or remove the hook, leaving every other setting as it was. True when the file changed."""
    from openshard.adapters.claude_hooks_install import (
        _read_settings,
        _write_settings,
        ensure_local_settings_ignored,
    )

    agent = AGENTS[key]
    path = root / agent.settings
    existed = path.exists()
    settings, error = _read_settings(path)
    if settings is None:
        raise click.ClickException(error or f"Cannot read {agent.name}'s settings.")
    hooks = settings.get("hooks", {})
    groups = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else None
    if not isinstance(groups, list) or any(not isinstance(g, dict) or not isinstance(g.get("hooks"), list) for g in groups):
        raise click.ClickException(f"{path} has a hooks layout Openshard does not know; it was left unchanged.")
    ours = {"matcher": agent.matcher,
            "hooks": [{"type": "command", "command": agent.command, "timeout": 10, **_ON_FAILURE}]}
    kept = [{**g, "hooks": rest} for g in groups if (rest := [h for h in g["hooks"] if not _is_ours(h, agent)])]
    wanted = kept if remove else [*kept, ours]
    if wanted == groups:
        return False
    if wanted:
        hooks["PreToolUse"] = wanted
    else:
        hooks.pop("PreToolUse", None)
    settings["hooks"] = hooks
    _write_settings(path, settings)
    if not remove and (key == "claude" or not existed):  # a shared .codex/hooks.json stays the user's to commit
        ensure_local_settings_ignored(root, rel=agent.settings, note="Openshard per-user control hook")
    return True


def installed(root: Path, key: str = "claude") -> bool:
    return _group(root, key) is not None


def _stops_on_failure(root: Path, key: str) -> bool:
    """False for a hook installed before it asked to stop the step when the check itself can't run."""
    from openshard.adapters.claude_hooks_install import _read_settings

    groups = (_read_settings(root / AGENTS[key].settings)[0] or {})["hooks"]["PreToolUse"]
    return all(h.get("onFailure") == "block" for g in groups if isinstance(g, dict)
               for h in g.get("hooks") or [] if _is_ours(h, AGENTS[key]))


def _group(root: Path, key: str) -> int | None:
    """Where Openshard's hook sits among the PreToolUse groups; None when it is not there."""
    from openshard.adapters.claude_hooks_install import _read_settings

    settings, _ = _read_settings(root / AGENTS[key].settings)
    hooks = (settings or {}).get("hooks")
    groups = hooks.get("PreToolUse") if isinstance(hooks, dict) else None
    return next((i for i, g in enumerate(groups if isinstance(groups, list) else [])
                 if isinstance(g, dict) and any(_is_ours(h, AGENTS[key]) for h in g.get("hooks") or [])), None)


def _state(root: Path, key: str) -> str:
    group = _group(root, key)
    if group is None:
        return "off"
    if key == "codex":
        from openshard.adapters.codex_trust import codex_hook_approved

        if not codex_hook_approved(root, "PreToolUse", group):
            return "installed, but not approved in Codex yet, so nothing is stopped. Open Codex here and run /hooks"
    if not _stops_on_failure(root, key):
        return f"on, but steps go through if the check can't start. Run `openshard control install {key}` again"
    return "on"


_HOW_TO_FIX = {
    "platform_login_unreadable": "your saved login is damaged. Run `openshard login` again.",
    "platform_sync_disabled": "OPENSHARD_PLATFORM_SYNC is off, so there is no way to fetch them. Remove it.",
}

_AGENT = click.argument("agent", type=click.Choice(list(AGENTS)))


@click.group("control")
def control_group() -> None:
    """Apply your organisation's rules to Claude Code or Codex before they edit a file or run a command."""


@control_group.command("install")
@_AGENT
def control_install(agent: str) -> None:
    """Turn the rules on for this repository, for you."""
    name = AGENTS[agent].name
    changed = configure(_root(), agent)
    click.echo(f"Openshard now checks {name}'s edits and commands against your organisation's rules."
               if changed else "Already on.")
    if agent == "codex":
        click.echo("One more step: open Codex here, run /hooks and approve it. Codex skips the hook until you do.")
        click.echo("Codex can't pause to ask you, so files that need approval are refused.")
    click.echo(f"{name} can edit the settings file this lives in. An administrator can make it permanent: "
               "see docs/agent-control.md.")


@control_group.command("uninstall")
@_AGENT
def control_uninstall(agent: str) -> None:
    """Turn the rules off for this repository."""
    click.echo("Turned off." if configure(_root(), agent, remove=True) else "It was not on.")


@control_group.command("status")
def control_status() -> None:
    """Say whether the rules are on here, and which rules apply."""
    from openshard.policy.agent_policy import current_policy
    from openshard.sync.policies import PolicyUnavailable, organisation_permissions

    root = _root()
    for key, agent in AGENTS.items():
        click.echo(f"{agent.name}: {_state(root, key)}")
    try:
        state = current_policy()
    except PolicyUnavailable as exc:
        click.echo("Rules: could not be read, so an agent that is on here is stopped at every edit and command.")
        click.echo("  To fix it: " + _HOW_TO_FIX.get(str(exc), "check your internet connection, then try again."))
        click.echo("  To work without your rules, run `openshard control uninstall` with the agent's name.")
        return
    if state is None or not state.applied:
        click.echo("Rules: none. " + ("Connect with `openshard login`." if state is None else "Add some in Settings, Policies."))
        return
    rules = organisation_permissions(state)
    click.echo(f"Rules: version {state.version}" + ("" if state.source == "fresh" else " (saved copy, Openshard unreachable)"))
    for label, values in (("Blocked files", rules.blocked_write_paths), ("Needs approval", rules.approval_write_paths),
                          ("Blocked commands", rules.blocked_command_prefixes)):
        if values:
            click.echo(f"  {label}: {', '.join(values)}")


@control_group.command("hook", hidden=True)
@_AGENT
def control_hook(agent: str) -> None:
    """The agent runs this before each edit or command."""
    from openshard.adapters.agent_control import run_hook

    run_hook(sys.stdin, sys.stdout, os.environ, agent=agent)
