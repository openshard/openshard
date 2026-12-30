"""``openshard hooks``: what each coding agent calls while it works. Installed by setup, not typed by people."""

from __future__ import annotations

import os
import sys

import click


@click.group("hooks", hidden=True)
def hooks_group() -> None:
    """Non-interactive hook entrypoints for coding agents (installed by `openshard mcp install claude`)."""


@hooks_group.command("claude")
@click.option(
    "--event",
    "event_override",
    default=None,
    help="Hook event name to assume when the payload carries no hook_event_name.",
)
@click.option(
    "--scope",
    type=click.Choice(["repo", "user"]),
    default="repo",
    show_default=True,
    help="user: the hook comes from Claude Code's user settings (`capture install claude --global`); "
         "events outside a git repository, or in a repository with its own Openshard hooks, are not delivered.",
)
def hooks_claude(event_override: str | None, scope: str) -> None:
    """Claude Code hook entrypoint: read one hook payload (JSON) from stdin and record it.

    Observational only. Never prompts, never blocks Claude Code, never
    prints to stdout (Claude Code injects hook stdout into the model's
    context for some events); diagnostics go to stderr. Always exits 0.
    Evidence lands in this repository's .openshard/runs.jsonl as normal
    Shard records readable via `openshard last`, `openshard mcp serve`, etc.
    """
    if scope == "user":
        from openshard.adapters.claude_user_hooks import run_user_scope_hook

        outcome = run_user_scope_hook(sys.stdin, env=os.environ, event_override=event_override)
        if os.environ.get("OPENSHARD_HOOK_DEBUG"):
            click.echo(f"openshard: user-level hook: {outcome}", err=True)
        return
    if os.environ.get("OPENSHARD_REPO_HOOK"):
        from openshard.adapters.claude_user_hooks import main_checkout_delivers

        if main_checkout_delivers(os.environ):
            return
    from openshard.adapters.claude_capture_client import run_hook_via_service

    run_hook_via_service(sys.stdin, env=os.environ, event_override=event_override)


@hooks_group.command("codex")
@click.option(
    "--event",
    "event_override",
    default=None,
    help="Hook event name to assume when the payload carries no hook_event_name.",
)
@click.option(
    "--no-spawn",
    "no_spawn",
    is_flag=True,
    default=False,
    help="Never start the capture service from this hook (used for Codex's short-timeout events).",
)
@click.option(
    "--scope", type=click.Choice(["repo", "user"]), default="repo", show_default=True,
    help="user: the hook comes from Codex's user folder (`capture install codex --global`); a session outside "
         "every git repository, or in one whose own Openshard hooks Codex runs, are not delivered.",
)
def hooks_codex(event_override: str | None, no_spawn: bool, scope: str) -> None:
    """Codex hook entrypoint: read one Codex hook payload (JSON) from stdin and record it.

    Installed into this repository's .codex/hooks.json by `openshard setup`
    / `openshard capture install codex`. Observational only: never prompts,
    never blocks Codex beyond a loopback POST to the local capture service,
    never prints to stdout (Codex reads hook stdout as a decision); always
    exits 0. Evidence lands in .openshard/runs.jsonl as normal Shard records.
    """
    if scope == "user":
        from openshard.adapters.codex_user_hooks import run_codex_user_hook

        run_codex_user_hook(sys.stdin, env=os.environ, event_override=event_override, spawn=not no_spawn)
        return
    from openshard.adapters.claude_capture_client import run_hook_via_service

    run_hook_via_service(sys.stdin, env=os.environ, event_override=event_override, agent="codex", spawn=not no_spawn)


@hooks_group.command("cursor")
@click.option(
    "--event",
    "event_override",
    default=None,
    help="Cursor hook event name, used only when the payload carries no hook_event_name.",
)
@click.option(
    "--no-spawn",
    "no_spawn",
    is_flag=True,
    default=False,
    help="Never start the capture service from this hook (used for Cursor's short-timeout sessionEnd).",
)
def hooks_cursor(event_override: str | None, no_spawn: bool) -> None:
    """Grok Build desktop app (formerly Cursor) hook entrypoint: read one hook payload (JSON) from stdin and record it.

    Installed into this repository's .cursor/hooks.json by `openshard setup`
    / `openshard capture install cursor`. Observational only: never blocks
    Cursor beyond a loopback POST to the local capture service, and its one
    stdout line is the decision reply Cursor requires -- always
    `{"continue": true}` for beforeSubmitPrompt and `{}` otherwise,
    regardless of whether capture succeeded. Always exits 0. Evidence lands
    in .openshard/runs.jsonl as normal Shard records.
    """
    from openshard.adapters.claude_capture_client import run_cursor_hook

    _label, reply = run_cursor_hook(sys.stdin, env=os.environ, event_override=event_override, spawn=not no_spawn)
    click.echo(reply)


@hooks_group.command("antigravity")
@click.option(
    "--event",
    "event_override",
    default=None,
    help="Antigravity hook event name (installed on the command line: Antigravity's payload does not name it).",
)
@click.option(
    "--no-spawn",
    "no_spawn",
    is_flag=True,
    default=False,
    help="Never start the capture service from this hook.",
)
def hooks_antigravity(event_override: str | None, no_spawn: bool) -> None:
    """Google Antigravity hook entrypoint: read one Antigravity hook payload (JSON) from stdin and record it.

    Installed into this repository's .agents/hooks.json by `openshard setup`
    / `openshard capture install antigravity`. Observational only: never
    blocks Antigravity beyond a loopback POST to the local capture service,
    and its one stdout line is the reply Antigravity requires --
    `{"decision": "stop"}` for Stop and `{}` otherwise, regardless of whether
    capture succeeded. Always exits 0. Evidence lands in
    .openshard/runs.jsonl as normal Shard records.
    """
    from openshard.adapters.claude_capture_client import run_antigravity_hook

    _label, reply = run_antigravity_hook(
        sys.stdin, env=os.environ, event_override=event_override, spawn=not no_spawn,
    )
    click.echo(reply)


@hooks_group.command("grok-build")
@click.option(
    "--event",
    "event_override",
    default=None,
    help="Grok Build hook event name (installed on the command line; hookEventName is the fallback).",
)
@click.option(
    "--no-spawn",
    "no_spawn",
    is_flag=True,
    default=False,
    help="Never start the capture service from this hook.",
)
def hooks_grok_build(event_override: str | None, no_spawn: bool) -> None:
    """Grok Build hook entrypoint: read one Grok Build hook payload (JSON) from stdin and record it.

    Installed into this repository's .grok/hooks/openshard.json by
    `openshard setup` / `openshard capture install grok-build`. Observational
    only: never blocks Grok Build beyond a loopback POST to the local capture
    service, never denies a tool (it prints `{}` and always exits 0, never 2).
    Evidence lands in .openshard/runs.jsonl as normal Shard records.
    """
    from openshard.adapters.claude_capture_client import run_grok_build_hook

    _label, reply = run_grok_build_hook(
        sys.stdin, env=os.environ, event_override=event_override, spawn=not no_spawn,
    )
    click.echo(reply)


@hooks_group.command("hermes")
@click.option(
    "--event",
    "event_override",
    default=None,
    help="Hermes hook event name, used only when the payload carries no hook_event_name.",
)
@click.option(
    "--no-spawn",
    "no_spawn",
    is_flag=True,
    default=False,
    help="Never start the capture service from this hook.",
)
def hooks_hermes(event_override: str | None, no_spawn: bool) -> None:
    """Hermes Agent hook entrypoint: read one Hermes shell-hook payload (JSON) from stdin and record it.

    Installed into Hermes' config.yaml (`hooks:`) by `openshard capture
    install hermes`. Observational only: never blocks, rewrites or escalates
    a Hermes tool call, injects no context, and its one stdout line is the
    empty object Hermes documents as a no-op, regardless of whether capture
    succeeded. Always exits 0. Evidence lands in .openshard/runs.jsonl as
    normal Shard records, for repositories that have opted in.
    """
    from openshard.adapters.claude_capture_client import run_hermes_hook

    _label, reply = run_hermes_hook(
        sys.stdin, env=os.environ, event_override=event_override, spawn=not no_spawn,
    )
    click.echo(reply)


@hooks_group.command("claude-status")
def hooks_claude_status() -> None:
    """Claude Code status-line entrypoint: read status JSON from stdin, print a status line.

    Configured as this repository's `statusLine` command by `openshard mcp
    install claude` (only when none was already configured). Its stdout IS
    the rendered status line, so this always prints something -- as a side
    effect, model id / cumulative session cost / token counts are recorded
    (best-effort, never blocking) so receipts can show them. Always exits 0.
    """
    from openshard.adapters.claude_capture_client import run_status_via_service

    click.echo(run_status_via_service(sys.stdin, env=os.environ))


def _observing_hook(name: str, agent_name: str, installed_in: str) -> None:
    """Register ``openshard hooks <name>`` for an agent whose hooks only ever watch."""

    @hooks_group.command(name, help=(
        f"{agent_name} hook entrypoint: read one JSON document from stdin and record it. Installed in "
        f"{installed_in} by `openshard capture install {name}`. It only watches: it prints `{{}}`, always "
        "exits 0 and never allows or denies anything."
    ))
    @click.option("--event", "event_override", default=None, help="The event, when the document does not name it.")
    @click.option("--no-spawn", is_flag=True, default=False, help="Never start the capture service from this hook.")
    def _hook(event_override: str | None, no_spawn: bool) -> None:
        from openshard.adapters.claude_capture_client import run_observing_hook

        _label, reply = run_observing_hook(
            name.replace("-", "_"), sys.stdin, env=os.environ, event_override=event_override, spawn=not no_spawn,
        )
        click.echo(reply)


_observing_hook("goose", "Goose", ".agents/plugins/openshard/")
_observing_hook("deep-agents", "Deep Agents Code", ".deepagents/hooks.json")
_observing_hook("pi", "Pi", ".pi/extensions/openshard.js")
_observing_hook("devin", "Devin", ".devin/hooks.v1.json")
_observing_hook("droid", "Factory Droid", ".factory/settings.local.json")
_observing_hook("muse-code", "Muse Code", ".muse/hooks.json")
