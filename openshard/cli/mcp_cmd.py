"""``openshard mcp``: serve the read-only MCP server, and add it to or remove it from Claude Code."""

from __future__ import annotations

import json
from pathlib import Path

import click


@click.group("mcp")
def mcp_group() -> None:
    """Model Context Protocol (MCP) server commands."""


@mcp_group.command("serve")
@click.option(
    "--repo-path",
    "repo_path",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Repository whose .openshard/runs.jsonl to read (default: current directory).",
)
def mcp_serve(repo_path: Path | None) -> None:
    """Start the local read-only Openshard MCP server over stdio.

    Exposes recent_shards, get_shard, get_receipt, search_history, and
    relevant_context to any MCP-compatible client (e.g. Claude Code) so it
    can read this repository's Openshard run history. Read-only; no config
    is written.
    Speaks MCP over stdio only -- do not print to stdout once this starts.
    """
    try:
        from openshard.mcp.server import serve_stdio
    except ImportError as exc:
        raise click.ClickException(str(exc))

    click.echo("[openshard] starting MCP server (stdio)...", err=True)
    serve_stdio(repo_path=repo_path)


@mcp_group.group("install")
def mcp_install_group() -> None:
    """Configure a coding agent to launch the local Openshard MCP server."""


@mcp_install_group.command("claude")
@click.option(
    "--repo-path",
    "repo_path",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Repository to bind the MCP server to (default: current directory).",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@click.option(
    "--no-hooks",
    "no_hooks",
    is_flag=True,
    default=False,
    help="Configure the MCP server only; skip the Claude Code auto-capture hooks.",
)
@click.option(
    "--no-statusline",
    "no_statusline",
    is_flag=True,
    default=False,
    help="Skip configuring the Claude Code status line (model/cost/token capture).",
)
def mcp_install_claude(repo_path: Path | None, as_json: bool, no_hooks: bool, no_statusline: bool) -> None:
    """Configure Claude Code for this repository: Openshard MCP server + auto-capture hooks.

    MCP: uses `claude mcp add` (local scope: private to you, bound to this
    one repository, never committed to git) so Claude Code can call
    Openshard's read-only history tools.

    Hooks: merges `openshard hooks claude` into this repository's
    `.claude/settings.local.json` (Claude Code's documented, project-local,
    not-shared settings file) so normal Claude Code sessions are recorded
    automatically as Shards/Receipts -- no `openshard import claude` needed.
    Unrelated hooks and settings are preserved. Pass --no-hooks to skip.

    Status line: also configures `statusLine` in the same settings file, the
    only official surface that reports model id, session cost, and token
    counts, so receipts can show them instead of Unknown/Not recorded. Only
    set when the project has no status line of its own yet -- an existing
    one is never replaced. Pass --no-statusline to skip.

    Restart Claude Code afterwards if it is already running. Safe to re-run;
    never creates duplicate entries.
    """
    from openshard.adapters.claude_hooks_install import (
        ClaudeHooksInstallResult,
        install_claude_hooks,
        install_claude_statusline,
    )
    from openshard.adapters.claude_mcp_install import install_claude_mcp

    result = install_claude_mcp(repo_path=repo_path)
    hooks_result: ClaudeHooksInstallResult | None = None
    statusline_result: ClaudeHooksInstallResult | None = None
    if result.status != "error" and not no_hooks and result.repo_root is not None:
        hooks_result = install_claude_hooks(repo_root=result.repo_root)
    if result.status != "error" and not no_hooks and not no_statusline and result.repo_root is not None:
        statusline_result = install_claude_statusline(repo_root=result.repo_root)

    hooks_failed = hooks_result is not None and hooks_result.status == "error"

    if as_json:
        payload = {
            "status": result.status,
            "repo_root": str(result.repo_root) if result.repo_root else None,
            "repo_identity": result.repo_identity,
            "command": result.command,
            "message": result.message,
            "warnings": result.warnings,
            "hooks": (
                {
                    "status": hooks_result.status,
                    "settings_path": str(hooks_result.settings_path) if hooks_result.settings_path else None,
                    "events": hooks_result.events,
                    "message": hooks_result.message,
                    "warnings": hooks_result.warnings,
                }
                if hooks_result is not None
                else {"status": "skipped"}
            ),
            "statusline": (
                {
                    "status": statusline_result.status,
                    "settings_path": str(statusline_result.settings_path) if statusline_result.settings_path else None,
                    "message": statusline_result.message,
                }
                if statusline_result is not None
                else {"status": "skipped"}
            ),
        }
        click.echo(json.dumps(payload, indent=2))
        if result.status == "error" or hooks_failed:
            raise SystemExit(1)
        return

    if result.status == "error":
        raise click.ClickException(result.message)

    from openshard.adapters.claude_mcp_install import MCP_TOOLS

    label = None
    if result.repo_identity:
        parts = result.repo_identity.split("/", 1)
        label = parts[1] if len(parts) == 2 else result.repo_identity
    elif result.repo_root is not None:
        label = result.repo_root.name

    click.echo("Openshard MCP installed for Claude Code.")
    if result.status == "already_installed":
        click.echo("(already configured; no changes made)")
    elif result.status == "updated":
        click.echo("(updated existing configuration for this repository)")
    click.echo(f"Repository: {label}")
    click.echo(f"Tools: {', '.join(MCP_TOOLS)}")
    for w in result.warnings:
        click.echo(f"  ! {w}")

    if hooks_result is None:
        click.echo("Auto-capture hooks: skipped (--no-hooks).")
    elif hooks_failed:
        click.echo(f"Auto-capture hooks: NOT configured. {hooks_result.message}")
    else:
        from openshard.adapters.claude_hooks_install import HOOK_EVENTS, SETTINGS_RELPATH

        state = {
            "installed": "installed",
            "updated": "updated",
            "already_installed": "already configured",
        }.get(hooks_result.status, hooks_result.status)
        click.echo(f"Auto-capture hooks: {state} ({SETTINGS_RELPATH.as_posix()})")
        click.echo(f"Hook events: {', '.join(HOOK_EVENTS)}")
        click.echo("Claude Code sessions in this repository are now recorded as Shards automatically.")
        for w in hooks_result.warnings:
            click.echo(f"  ! {w}")

    if statusline_result is None:
        click.echo("Status line (model/cost/token capture): skipped.")
    elif statusline_result.status == "error":
        click.echo(f"Status line: NOT configured. {statusline_result.message}")
    elif statusline_result.status == "skipped_existing":
        click.echo(f"Status line: not changed. {statusline_result.message}")
    else:
        state = {"installed": "installed", "already_installed": "already configured"}.get(
            statusline_result.status, statusline_result.status
        )
        click.echo(f"Status line: {state}. Receipts can now show model/cost/token data when available.")

    click.echo("\nRestart Claude Code if it is already running.")
    if hooks_failed:
        raise SystemExit(1)


@mcp_group.group("uninstall")
def mcp_uninstall_group() -> None:
    """Remove Openshard's Claude Code configuration for a repository."""


@mcp_uninstall_group.command("claude")
@click.option(
    "--repo-path",
    "repo_path",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Repository to remove Claude Code configuration from (default: current directory).",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
def mcp_uninstall_claude(repo_path: Path | None, as_json: bool) -> None:
    """Remove the Openshard MCP entry, auto-capture hooks, and status line for this repository.

    Reverses `openshard mcp install claude` / `openshard setup`. Only
    Openshard's own entries are removed -- identified the same way they were
    installed (exact command match) -- so unrelated Claude Code
    configuration is never touched. A status line that is not Openshard's
    own is left alone. Local Shard/Receipt history under `.openshard/` is
    never deleted by this command.
    """
    from openshard.adapters.claude_capture_service import stop_service
    from openshard.adapters.claude_hooks_install import (
        uninstall_claude_hooks,
        uninstall_claude_statusline,
    )
    from openshard.adapters.claude_mcp_install import find_repo_root, uninstall_claude_mcp

    mcp_result = uninstall_claude_mcp(repo_path=repo_path)
    root = mcp_result.repo_root or find_repo_root(repo_path)
    hooks_result = uninstall_claude_hooks(repo_root=root) if root is not None else None
    statusline_result = uninstall_claude_statusline(repo_root=root) if root is not None else None
    # The capture service is per user, not per repository; stopping it here
    # leaves nothing of Openshard running after an uninstall. Any other
    # repository still configured simply restarts it at its next session
    # start (or status-line render).
    service_result = stop_service()

    any_error = (
        mcp_result.status == "error"
        or (hooks_result is not None and hooks_result.status == "error")
        or (statusline_result is not None and statusline_result.status == "error")
    )
    any_removed = (
        mcp_result.status == "removed"
        or (hooks_result is not None and hooks_result.status == "removed")
        or (statusline_result is not None and statusline_result.status == "removed")
    )

    if as_json:
        payload = {
            "mcp": {"status": mcp_result.status, "message": mcp_result.message},
            "hooks": (
                {"status": hooks_result.status, "events": hooks_result.events, "message": hooks_result.message}
                if hooks_result is not None
                else {"status": "skipped"}
            ),
            "statusline": (
                {"status": statusline_result.status, "message": statusline_result.message}
                if statusline_result is not None
                else {"status": "skipped"}
            ),
            "capture_service": service_result,
        }
        click.echo(json.dumps(payload, indent=2))
        if any_error:
            raise SystemExit(1)
        return

    if any_removed:
        click.echo("Openshard Claude Code configuration removed.")
    else:
        click.echo("No Openshard Claude Code configuration was found to remove.")
    click.echo(f"MCP: {mcp_result.status.replace('_', ' ')}. {mcp_result.message}")
    if hooks_result is not None:
        click.echo(f"Auto-capture hooks: {hooks_result.status.replace('_', ' ')}. {hooks_result.message}")
    if statusline_result is not None:
        click.echo(f"Status line: {statusline_result.status.replace('_', ' ')}. {statusline_result.message}")
    if service_result.get("was_running"):
        click.echo("Capture service: stopped." if service_result.get("stopped") else
                   "Capture service: still draining; run `openshard capture stop` to check.")
    else:
        click.echo("Capture service: not running.")
    click.echo("\nLocal Shard/Receipt history under .openshard/ was not touched.")
    if any_error:
        raise SystemExit(1)
