"""``openshard setup --everywhere``: one setup for every place a person works with Claude.

1. This computer: Openshard's user-level Claude Code hooks, so every Claude Code
   session here (terminal or the desktop app's Code tab) gets Receipts, in
   whichever repository it works.
2. The Platform: link this computer once (``openshard login``), so Receipts leave it.
3. Claude chats that write code (desktop, web, phone): they run on a fresh cloud
   machine this computer cannot reach, so a plugin for the person's Claude account
   carries the hooks there (``openshard plugin claude``).

Each step says what it did and what is still the person's to do. Nothing is
claimed working that this command did not check.
"""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import click


def setup_options(fn):
    """Register local, repository and Claude setup options together."""
    options = [
        click.option("--include", multiple=True, type=click.Choice(["codex", "opencode", "cursor", "antigravity", "grok-build", "goose", "deep-agents", "pi", "droid"]),
                      help="Also configure a local agent even when its CLI is missing. Repeat for multiple agents."),
        click.option("--agent", "as_agent", is_flag=True, default=False,
                      help="Read-only machine-readable status; makes no changes (for agent/CI use)."),
        click.option("--json", "as_json", is_flag=True, default=False,
                      help="Run setup and print the result as JSON (implied by --agent)."),
        click.option("--yes", "-y", "assume_yes", is_flag=True, default=False,
                      help="Non-interactive: skip the provider onboarding wizard even in a TTY."),
        click.option(
            "--repo-path",
            "repo_path",
            type=click.Path(exists=True, file_okay=False, path_type=Path),
            default=None,
            help="Repository to configure Claude Code for (default: current directory).",
        ),
        click.option("--repo", "repo_level", is_flag=True, default=False,
                      help="Only write committable repository config so cloud agents pick OpenShard up (no credentials)."),
        click.option("--dry-run", is_flag=True, default=False, help="With --repo: print what would change; write nothing."),
        click.option("--agents", default=None, help="With --repo: claude,cursor,copilot,openhands,devcontainer (default) "
                      "or devin,amp,replicas,boat (printed snippets)."),
        click.option("--no-commit-trailers", is_flag=True, help="Don't mark agent commits (docs/commit-trailers.md)."),
        click.option("--everywhere", is_flag=True, default=False,
                     help="Set up capture for every place you use Claude: this computer, the Platform link, "
                          "and a plugin for Claude chats that write code (docs/claude-plugin.md)."),
        click.option("--token-file", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None,
                     help="With --everywhere: a file holding a connected-capture credential (osc_...)."),
        click.option("--plugin-path", type=click.Path(dir_okay=False, path_type=Path), default=None,
                     help="With --everywhere: where to write openshard.plugin (default: Desktop, else home)."),
        click.option("--install-spec", default=None,
                     help="With --everywhere: what the plugin installs on a new cloud machine."),
        click.option("--no-cloud", is_flag=True, default=False, help="With --everywhere: skip the Claude chats plugin."),
    ]
    for option in reversed(options):
        fn = option(fn)
    return click.pass_context(fn)


def run_from_setup(ctx: click.Context, *, conflicting: bool, token_file: Path | None, plugin_path: Path | None,
                   install_spec: str | None, no_cloud: bool) -> None:
    """``setup --everywhere``, as the ``setup`` command calls it."""
    if conflicting:
        raise click.UsageError("--everywhere cannot be combined with local, repository or output options.")
    if no_cloud and (token_file is not None or plugin_path is not None or install_spec is not None):
        raise click.UsageError("--no-cloud cannot be combined with plugin options.")
    run(ctx, token_file=token_file, plugin_path=plugin_path, install_spec=install_spec, skip_cloud=no_cloud)


def agents_page(endpoint: str) -> str | None:
    """The Platform web page that creates a connected-capture credential, when it can be told. Never raises."""
    try:
        parts = urlsplit(endpoint)
        host = parts.hostname or ""
        if not host.startswith("api."):
            return None
        netloc = "app." + host[len("api."):] + (f":{parts.port}" if parts.port else "")
        return urlunsplit((parts.scheme, netloc, "/settings/agents", "", ""))
    except ValueError:
        return None


def default_plugin_path() -> Path:
    desktop = Path.home() / "Desktop"
    return (desktop if desktop.is_dir() else Path.home()) / "openshard.plugin"


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def run(ctx: click.Context, *, token_file: Path | None, plugin_path: Path | None, install_spec: str | None,
        skip_cloud: bool) -> None:
    from openshard import __version__
    from openshard.adapters.claude_plugin import (
        DEFAULT_INSTALL_SPEC,
        Connection,
        PluginError,
        build_plugin,
    )
    from openshard.adapters.claude_user_hooks import install_user_hooks
    from openshard.cli.plugin_cmd import ensure_credential_belongs
    from openshard.sync.config import resolve_link

    todo: list[str] = []
    click.echo("1. This computer (Claude Code in a terminal or the desktop app's Code tab)")
    hooks = install_user_hooks()
    if hooks.status == "error":
        click.echo(f"   Not done: {hooks.message}")
        todo.append("Fix the Claude Code settings error above, then run this again.")
    else:
        click.echo(f"   Done: {hooks.message}")
        click.echo("   Open Claude Code sessions pick this up when they restart.")

    click.echo("\n2. The Platform (so Receipts leave this computer)")
    link = resolve_link()
    if link is None and _interactive():
        from openshard.cli.login_cmd import login_cmd

        ctx.invoke(login_cmd, endpoint=None, no_browser=False, repo_path=None, as_json=False)
        link = resolve_link()
    if link is None:
        click.echo("   Not done: this computer is not linked.")
        todo.append("Run `openshard login` to link this computer to the Platform.")
    else:
        click.echo(f"   Done: linked to organisation {link.organisation_id} at {link.endpoint}.")

    click.echo("\n3. Claude chats that write code (desktop, web, phone)")
    if skip_cloud:
        click.echo("   Skipped (--no-cloud).")
    elif link is None:
        click.echo("   Not done: needs the Platform link from step 2.")
    else:
        try:
            token = token_file.read_text(encoding="utf-8").strip() if token_file is not None else ""
        except (OSError, UnicodeError) as exc:
            raise click.ClickException("Cannot read the capture credential as UTF-8.") from exc
        if not token and _interactive():
            page = agents_page(link.endpoint)
            click.echo("   Chats run on a fresh cloud machine each time; a plugin for your Claude account")
            click.echo("   brings capture there. It needs a connected-capture credential (osc_...), which")
            click.echo("   can only add capture evidence, never read Receipts.")
            click.echo(f"   Create one at {page or 'the Platform: Settings -> Agents'} and paste it here.")
            token = click.prompt("   Credential (hidden; Enter to skip)", default="", show_default=False,
                                 hide_input=True).strip()
        if not token:
            click.echo("   Not done: no credential given.")
            todo.append("Run `openshard plugin claude --token-file <file>` to cover Claude chats.")
        else:
            if not token.startswith("osc_"):
                raise click.UsageError("Not done: credential is not valid. Use an osc_ credential from Settings -> Agents.")
            out = plugin_path or default_plugin_path()
            ensure_credential_belongs(link.endpoint, link.organisation_id, token)
            try:
                build_plugin(out, version=__version__, install_spec=install_spec or DEFAULT_INSTALL_SPEC,
                             connection=Connection(endpoint=link.endpoint, organisation_id=link.organisation_id,
                                                   token=token))
            except PluginError as exc:
                raise click.ClickException(f"Plugin not written: {exc}.") from exc
            else:
                click.echo(f"   Wrote {out}")
                todo.append(f"Add {out.name} to your Claude account once: Customize -> Plugins "
                            "(keep the file private, it contains your capture credential).")

    click.echo("")
    if todo:
        click.echo("Still to do:")
        for item in todo:
            click.echo(f"  - {item}")
    if link is not None and hooks.status != "error":
        click.echo("Run a small Claude Code task, then check the Platform for its Receipt.")
