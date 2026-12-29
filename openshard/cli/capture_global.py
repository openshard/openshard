"""``openshard capture install|uninstall claude|codex --global``: hooks in the agent's own user settings."""
from __future__ import annotations

import json

import click


def run(agent: str, *, install: bool, as_json: bool) -> None:
    """Install or remove Openshard's user-level hooks for *agent* and report the result."""
    from openshard.adapters import claude_user_hooks, codex_user_hooks
    from openshard.adapters.codex_trust import GLOBAL_HOOKS_NEXT_STEP
    from openshard.sync.config import load_link

    codex = agent == "codex"
    if codex:
        result = (codex_user_hooks.install_codex_user_hooks if install else codex_user_hooks.uninstall_codex_user_hooks)()
    else:
        result = (claude_user_hooks.install_user_hooks if install else claude_user_hooks.uninstall_user_hooks)()
    name = "Codex" if codex else "Claude Code"
    linked = load_link() is not None
    if as_json:
        click.echo(json.dumps({
            "scope": "user",
            "status": result.status,
            "settings_path": str(result.settings_path) if result.settings_path else None,
            "events": result.events,
            "message": result.message,
            "platform_linked": linked,
            **({"next_step": GLOBAL_HOOKS_NEXT_STEP} if codex and install and result.status != "error" else {}),
        }, indent=2))
    else:
        click.echo(result.message)
        if result.settings_path is not None:
            click.echo(f"  settings: {result.settings_path}")
        if install and result.status != "error":
            if codex:
                click.echo(f"  ! {GLOBAL_HOOKS_NEXT_STEP}")
                click.echo("  After that, every git repository and worktree Codex works in gets Receipts.")
            else:
                click.echo("  Every git repository Claude Code works in now gets Receipts, with no per-repository setup.")
            click.echo("  Repositories with their own Openshard hooks keep using them; nothing is recorded twice.")
            if not codex:
                click.echo("  A session started outside a repository is followed into the repositories it edits.")
            click.echo(f"  Restart open {name} sessions to pick this up.")
            if not linked:
                click.echo("  Receipts stay on this computer until you run `openshard login` (once, for every repository).")
    if result.status == "error":
        raise SystemExit(1)
