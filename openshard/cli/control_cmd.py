"""``openshard control``: apply the organisation's rules to Claude Code before it acts."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import click

HOOK_COMMAND = "openshard control hook claude"
MATCHER = "Bash|PowerShell|Edit|Write|MultiEdit|NotebookEdit"
SETTINGS = ".claude/settings.local.json"


def _root() -> Path:
    from openshard.util.git import run_git

    top = run_git(Path.cwd(), ["rev-parse", "--show-toplevel"])
    return Path(top.strip()) if top and top.strip() else Path.cwd()


def _is_ours(hook: object) -> bool:
    return isinstance(hook, dict) and hook.get("command") == HOOK_COMMAND


def configure(root: Path, *, remove: bool = False) -> bool:
    """Add or remove the hook, leaving every other setting as it was. True when the file changed."""
    from openshard.adapters.claude_hooks_install import (
        _read_settings,
        _write_settings,
        ensure_local_settings_ignored,
    )

    path = root / SETTINGS
    settings, error = _read_settings(path)
    if settings is None:
        raise click.ClickException(error or "Cannot read Claude Code's settings.")
    hooks = settings.get("hooks", {})
    groups = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else None
    if not isinstance(groups, list) or any(not isinstance(g, dict) or not isinstance(g.get("hooks"), list) for g in groups):
        raise click.ClickException(f"{path} has a hooks layout Openshard does not know; it was left unchanged.")
    ours = {"matcher": MATCHER, "hooks": [{"type": "command", "command": HOOK_COMMAND, "timeout": 10}]}
    kept = [{**g, "hooks": rest} for g in groups if (rest := [h for h in g["hooks"] if not _is_ours(h)])]
    wanted = kept if remove else [*kept, ours]
    if wanted == groups:
        return False
    if wanted:
        hooks["PreToolUse"] = wanted
    else:
        hooks.pop("PreToolUse", None)
    settings["hooks"] = hooks
    _write_settings(path, settings)
    if not remove:
        ensure_local_settings_ignored(root, rel=SETTINGS, note="Openshard per-user control hook")
    return True


def installed(root: Path) -> bool:
    from openshard.adapters.claude_hooks_install import _read_settings

    settings, _ = _read_settings(root / SETTINGS)
    hooks = (settings or {}).get("hooks")
    groups = hooks.get("PreToolUse") if isinstance(hooks, dict) else None
    return any(_is_ours(h) for g in groups or [] if isinstance(g, dict) for h in g.get("hooks") or [])


_AGENT = click.argument("agent", type=click.Choice(["claude"]))


@click.group("control")
def control_group() -> None:
    """Apply your organisation's rules to Claude Code before it edits a file or runs a command."""


@control_group.command("install")
@_AGENT
def control_install(agent: str) -> None:
    """Turn the rules on for this repository, for you."""
    changed = configure(_root())
    click.echo("Openshard now checks Claude Code's edits and commands against your organisation's rules."
               if changed else "Already on.")
    click.echo("Claude can edit the settings file this lives in. An administrator can make it permanent: "
               "see docs/agent-control.md.")


@control_group.command("uninstall")
@_AGENT
def control_uninstall(agent: str) -> None:
    """Turn the rules off for this repository."""
    click.echo("Turned off." if configure(_root(), remove=True) else "It was not on.")


@control_group.command("status")
def control_status() -> None:
    """Say whether the rules are on here, and which rules apply."""
    from openshard.policy.agent_policy import current_policy
    from openshard.sync.policies import PolicyUnavailable, organisation_permissions

    click.echo(f"Claude Code: {'on' if installed(_root()) else 'off'}")
    try:
        state = current_policy()
    except PolicyUnavailable:
        click.echo("Rules: could not be read. Claude Code will ask you before each edit or command.")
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
    """Claude Code runs this before each edit or command."""
    from openshard.adapters.agent_control import run_hook

    run_hook(sys.stdin, sys.stdout, os.environ)
