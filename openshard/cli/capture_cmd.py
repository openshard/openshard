"""``openshard capture``: the local capture service, and connecting each agent to it."""

from __future__ import annotations

import json
from pathlib import Path

import click


@click.group("capture")
def capture_group() -> None:
    """The local capture service every supported agent shares, and its per-agent integrations."""


_AGENT_CHOICE = click.Choice(
    ["claude", "codex", "opencode", "cursor", "antigravity", "hermes", "grok-build", "goose", "deep-agents", "pi", "devin"], case_sensitive=False
)


def _agent_key(agent: str) -> str:
    """The internal agent key for a CLI choice (``grok-build`` -> ``grok_build``)."""
    return "claude_code" if agent.lower() == "claude" else agent.lower().replace("-", "_")


def _render_agent_result(result, *, verb: str) -> None:
    from openshard.adapters.agent_setup import agent_label

    label = agent_label(result.agent)
    click.echo(f"{label} capture: {result.status.replace('_', ' ')}. {result.message}")
    for w in result.warnings:
        click.echo(f"  ! {w}")
    for step in result.next_steps:
        click.echo(f"  ! {step}")
    if verb == "install" and result.configured and result.agent == "hermes":
        click.echo(
            f"\n{label} sessions in git repositories that have an .openshard/ directory are now recorded as "
            "Shards automatically (the hooks are user-global; run this in each repository you want captured)."
        )
        click.echo(f"Start a new {label} session; sessions already running keep their old hooks.")
    elif verb == "install" and result.configured:
        when = "will be recorded as Shards once you have done that" if result.agent == "codex" and result.next_steps \
            else "are now recorded as Shards automatically"
        click.echo(f"\n{label} sessions in this repository {when}.")
        if result.agent != "cursor":  # the desktop app hot-reloads .cursor/hooks.json
            click.echo(f"Restart {label} if it is already running.")
    if verb == "uninstall":
        click.echo("\nLocal Shard/Receipt history under .openshard/ was not touched.")


@capture_group.command("install")
@click.argument("agent", type=_AGENT_CHOICE)
@click.option(
    "--repo-path", "repo_path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=None,
    help="Repository to configure (default: current directory).",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@click.option("--defer-service", is_flag=True, default=False,
              help="Install hooks before a hosted agent launches; start the capture service on its first native hook.")
@click.option("--workspace", "workspace", type=click.Path(exists=True, file_okay=False, path_type=Path), default=None,
              help="claude only: a directory holding several checkouts (a multi-repository cloud session's start directory).")
@click.option("--learn", "learn", is_flag=True, default=False,
              help="claude/codex: also install the hosted prompt-learning hook (`openshard learn hook <agent> --hosted`), "
                   "so each prompt receives bounded verified check history for this repository before the agent starts.")
@click.option("--global", "global_scope", is_flag=True, default=False,
              help="claude and codex: install once in the agent's user settings, so every git repository and worktree "
                   "it works in is captured with no per-repository setup.")
def capture_install(
    agent: str, repo_path: Path | None, as_json: bool, defer_service: bool, workspace: Path | None, learn: bool,
    global_scope: bool,
) -> None:
    """Configure passive capture without requiring the agent CLI on PATH.

    claude: merges OpenShard HTTP hooks and the startup watchdog into
    .claude/settings.local.json. It does not install Claude or its MCP server.
    Use --defer-service in prelaunch scripts so the service inherits the
    launched runtime's network proxy and credentials from its first hook.
    --learn adds the opt-in hosted learning hook beside the capture hooks (see
    `openshard learn install --hosted`); in a connected cloud environment it
    reads advisory check history with the connection's own credential, scoped
    by the Platform to repositories that connection has captured.

    codex: merges `openshard hooks codex` into .codex/hooks.json (project-local;
    unrelated hooks preserved). opencode: writes the OpenShard plugin to
    .opencode/plugins/openshard.js (never overwrites a file that is not
    OpenShard's). cursor: merges `openshard hooks cursor` into
    .cursor/hooks.json, which the Grok Build desktop app (formerly Cursor)
    reads (project-local; unrelated hooks preserved; no restart needed). antigravity: adds an `openshard` hook to
    .agents/hooks.json (project-local; other named hooks preserved). hermes:
    adds `openshard hooks hermes` to the `hooks:` section of Hermes' user-global
    config.yaml (other hooks preserved) and records Hermes' first-use consent
    in its shell-hooks allowlist; it works outside a repository, and a
    repository is captured once it has an .openshard/ directory (created when
    you run this inside it). All are idempotent and target the shared local
    grok-build: writes OpenShard's own .grok/hooks/openshard.json (Grok Build runs project
    hooks only for a trusted folder: `/hooks-trust` or `--trust`). goose, deep-agents, pi: write
    .agents/plugins/openshard/, .deepagents/hooks.json and .pi/extensions/openshard.js in this repository.
    devin: writes .devin/hooks.v1.json, following Devin's documentation; not yet tried with a real Devin. All are
    idempotent and target the shared local capture service. Safe to re-run.
    """
    from openshard.adapters.agent_setup import install_agent
    from openshard.adapters.claude_mcp_install import find_repo_root
    from openshard.adapters.claude_setup import ensure_capture_service

    if learn and agent.lower() not in ("claude", "codex"):
        raise click.ClickException("--learn is supported for claude and codex only.")

    if global_scope:
        if agent.lower() not in ("claude", "codex"):
            raise click.ClickException("--global is supported for claude and codex only.")
        if workspace is not None or repo_path is not None or learn:
            raise click.ClickException("--global cannot be combined with --workspace, --repo-path or --learn.")
        from openshard.cli.capture_global import run as capture_global

        capture_global(agent.lower(), install=True, as_json=as_json)
        return

    if workspace is not None:
        if agent.lower() != "claude":
            raise click.ClickException("--workspace is supported for claude only.")
        from openshard.adapters.claude_capture_client import resolve_port
        from openshard.adapters.claude_workspace import checkouts, install_workspace

        ws_service = {"state": "deferred", "port": resolve_port()} if defer_service else ensure_capture_service()
        ws_port = ws_service.get("port")
        outcome = install_workspace(workspace, port=ws_port if isinstance(ws_port, int) else None)
        learning: dict | None = None
        if learn and outcome["status"] != "error":
            # Prompt hooks load from the directory the session starts in: the
            # workspace for several repositories, a checkout for one.
            learning = _install_hosted_learning("claude", [*checkouts(Path(workspace).resolve()), Path(workspace).resolve()])
        if as_json:
            click.echo(json.dumps({**outcome, "capture_service": ws_service, **({"learning": learning} if learning else {})}, indent=2))
        else:
            click.echo(outcome["message"])
            for name, status in (outcome.get("checkouts") or {}).items():
                click.echo(f"  {name}: {status}")
            _render_hosted_learning(learning)
        if outcome["status"] == "error":
            raise SystemExit(1)
        return
    root = find_repo_root(repo_path)
    if root is None and agent.lower() != "hermes":
        raise click.ClickException("Not inside a git repository. Run this from within a repository.")
    service: dict
    if defer_service:
        from openshard.adapters.claude_capture_client import resolve_port

        service = {"state": "deferred", "port": resolve_port()}
    else:
        service = ensure_capture_service()
    result = install_agent(_agent_key(agent), repo_root=root, port=service.get("port") or None)
    learning = None
    if learn and result.status != "error" and root is not None:
        learning = _install_hosted_learning(agent.lower(), [root])
    if as_json:
        click.echo(json.dumps({**result.to_dict(), "capture_service": service, **({"learning": learning} if learning else {})}, indent=2))
    else:
        _render_agent_result(result, verb="install")
        if defer_service:
            click.echo("Capture service startup is deferred until the first native hook.")
        _render_hosted_learning(learning)
    if result.status == "error":
        raise SystemExit(1)


def _install_hosted_learning(agent: str, roots: list[Path]) -> dict:
    """Add the hosted prompt-learning hook beside the capture hooks in each *roots* entry. Never raises."""
    from openshard.learning.external_install import configure

    installed: dict[str, str] = {}
    warnings: list[str] = []
    for directory in roots:
        try:
            outcome = configure(directory, agent, hosted=True)
            installed[str(directory)] = outcome["change"]
            if outcome.get("warning"):
                warnings.append(f"{directory}: {outcome['warning']}")
        except (ValueError, OSError) as exc:
            installed[str(directory)] = "error"
            warnings.append(f"{directory}: {exc}")
    return {
        "hook": f"openshard learn hook {agent} --hosted",
        "installed": installed,
        "warnings": warnings,
        "note": "Advisory context only. A connected cloud credential reads check history solely for repositories it has captured; the agent's own choices are never changed by Openshard.",
    }


def _render_hosted_learning(learning: dict | None) -> None:
    if not learning:
        return
    changes = ", ".join(f"{Path(path).name or path}: {change}" for path, change in learning["installed"].items())
    click.echo(f"Hosted prompt learning ({learning['hook']}): {changes}")
    for warning in learning["warnings"]:
        click.echo(f"  warning: {warning}", err=True)


@capture_group.command("uninstall")
@click.argument("agent", type=_AGENT_CHOICE)
@click.option(
    "--repo-path", "repo_path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=None,
    help="Repository to remove the configuration from (default: current directory).",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@click.option("--global", "global_scope", is_flag=True, default=False,
              help="claude and codex: remove the hooks `capture install <agent> --global` put in that agent's user settings.")
def capture_uninstall(agent: str, repo_path: Path | None, as_json: bool, global_scope: bool) -> None:
    """Remove Openshard's capture integration for one agent.

    Only OpenShard's own entries/files are removed; unrelated hooks, plugins
    and settings survive. Local history under .openshard/ is never deleted.
    The shared capture service keeps running for other agents. hermes: removes
    OpenShard's entries from Hermes' user-global config.yaml and allowlist
    (for every repository), and works outside a repository.
    """
    from openshard.adapters.agent_setup import uninstall_agent
    from openshard.adapters.claude_mcp_install import find_repo_root

    if global_scope:
        if agent.lower() not in ("claude", "codex"):
            raise click.ClickException("--global is supported for claude and codex only.")
        if repo_path is not None:
            raise click.ClickException("--global cannot be combined with --repo-path.")
        from openshard.cli.capture_global import run as capture_global

        capture_global(agent.lower(), install=False, as_json=as_json)
        return
    root = find_repo_root(repo_path)
    if root is None and agent.lower() != "hermes":
        raise click.ClickException("Not inside a git repository. Run this from within a repository.")
    result = uninstall_agent(_agent_key(agent), repo_root=root)
    if as_json:
        click.echo(json.dumps(result.to_dict(), indent=2))
    else:
        _render_agent_result(result, verb="uninstall")
    if result.status == "error":
        raise SystemExit(1)


def _foreign_capture_service_detail(status: dict) -> str:
    """Why a running capture service is not one this installation can use (see ``service_status``)."""
    port = status.get("port")
    if status.get("credential") == "refused":
        return (
            f"the service on 127.0.0.1:{port} does not accept this installation's capture token "
            "(it was started from another OpenShard home or user account), so it refuses every "
            "event from here; run `openshard setup` to start one for this installation"
        )
    return (
        f"the service on 127.0.0.1:{port} cannot be confirmed as this installation's (an older "
        "OpenShard started it, and this home's state file does not name it); run `openshard setup` "
        "to start one for this installation"
    )


def _stale_capture_service_detail(status: dict) -> str:
    from openshard.adapters.capture_refresh import stale_detail

    return stale_detail(status)


def _render_capture_status(status: dict) -> None:
    if status.get("running") and status.get("credential") in ("refused", "unknown"):
        click.echo(f"Capture service: not this installation's ({_foreign_capture_service_detail(status)})")
        return
    if status.get("running") and status.get("stale_version"):
        click.echo(f"Capture service: stale ({_stale_capture_service_detail(status)})")
    if status.get("running"):
        click.echo(f"Capture service: running on 127.0.0.1:{status['port']} (pid {status.get('pid')})")
        from openshard.adapters.capture_refresh import status_version_line

        if version_line := status_version_line(status):
            click.echo(version_line)
        uptime = status.get("uptime_seconds")
        if isinstance(uptime, (int, float)):
            click.echo(f"  uptime:   {int(uptime)}s")
        stats = status.get("stats") or {}
        if stats:
            click.echo(
                f"  events:   {stats.get('queued', 0)} queued, {stats.get('replayed', 0)} folded, "
                f"{status.get('pending', 0)} pending, {stats.get('replay_errors', 0)} errors"
            )
            rejected = stats.get("rejected", 0)
            corrupt = stats.get("corrupt_lines", 0)
            if rejected or corrupt:
                click.echo(
                    f"  refused:  {rejected} unauthenticated request(s) refused, "
                    f"{corrupt} queued event(s) quarantined as undecodable"
                )
            by_agent = stats.get("by_agent")
            if isinstance(by_agent, dict) and by_agent:
                # Per-agent accepted deliveries: this is the honest signal for
                # "is this agent's capture actually working" -- an agent whose
                # config exists but which never delivers (e.g. an OpenCode that
                # is not loading the plugin) simply does not appear here.
                parts = []
                for agent in sorted(by_agent):
                    entry = by_agent.get(agent)
                    if isinstance(entry, dict):
                        parts.append(f"{agent} {int(entry.get('received') or 0)}")
                if parts:
                    click.echo(f"  by agent: {', '.join(parts)} (accepted since start)")
        timing = status.get("blocking_ms") or {}
        if timing.get("n"):
            click.echo(
                f"  blocking: p50 {timing.get('p50_ms')}ms, p95 {timing.get('p95_ms')}ms "
                f"(last {timing.get('window')} of {timing.get('n')} requests)"
            )
    else:
        click.echo(f"Capture service: not running (expected on 127.0.0.1:{status['port']})")
        if status.get("stale_state"):
            click.echo("  a stale state file from a previous instance will be cleaned up on next start")


@capture_group.command("status")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
def capture_status(as_json: bool) -> None:
    """Show whether the capture service is running, and what it has processed."""
    from openshard.adapters.claude_capture_service import service_status

    status = service_status()
    if as_json:
        click.echo(json.dumps(status, indent=2))
        return
    _render_capture_status(status)


@capture_group.command("start")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
def capture_start(as_json: bool) -> None:
    """Start the capture service if it is not already running (idempotent)."""
    from openshard.adapters.claude_capture_client import ensure_service
    from openshard.adapters.claude_capture_service import service_status

    port, state = ensure_service()
    status = service_status()
    if as_json:
        click.echo(json.dumps({"state": state, "port": port, **status}, indent=2))
    else:
        click.echo({"running": "Capture service already running.", "started": "Capture service started.",
                    "disabled": "Capture service disabled (OPENSHARD_CAPTURE_DISABLE).",
                    "unavailable": "Capture service could not be started."}[state])
        _render_capture_status(status)
    if state == "unavailable":
        raise SystemExit(1)


@capture_group.command("stop")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
def capture_stop(as_json: bool) -> None:
    """Stop the capture service (it drains queued events first). Sessions restart it as needed."""
    from openshard.adapters.claude_capture_service import stop_service

    result = stop_service()
    if as_json:
        click.echo(json.dumps(result, indent=2))
    elif result.get("foreign"):
        click.echo(f"Capture service: {_foreign_capture_service_detail({**result, 'credential': 'refused'})}; "
                   "not stopped.")
    elif not result["was_running"]:
        click.echo("Capture service was not running.")
    elif result["stopped"]:
        click.echo("Capture service stopped.")
    else:
        click.echo("Capture service did not stop in time; it may still be draining. Re-run to check.")
    if result["was_running"] and not result["stopped"]:
        raise SystemExit(1)


@capture_group.command("rotate-token")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
def capture_rotate_token(as_json: bool) -> None:
    """Replace the local capture token; re-run `openshard setup` in each repository afterwards.

    The token authenticates hook events to the local capture service. It
    is never printed. Claude Code hooks carry a repository-scoped
    capability derived from it, so after rotating you must re-run setup
    (or start a new Claude Code session, which upgrades the hooks itself)
    in every repository that captures Claude Code sessions.
    """
    from openshard.adapters.capture_auth import rotate_token, token_path

    new = rotate_token()
    result = {"rotated": new is not None, "token_path": token_path()}
    if as_json:
        click.echo(json.dumps(result, indent=2))
    elif new is None:
        click.echo(f"Could not write a new capture token to {token_path()}.")
    else:
        click.echo("Capture token rotated. Re-run `openshard setup` in each repository that captures Claude Code.")
    if new is None:
        raise SystemExit(1)


@capture_group.command("serve", hidden=True)
@click.option("--port", "port", type=int, default=None, help="Bind this port instead of the default range.")
@click.option("--idle-timeout", "idle_timeout", type=float, default=None,
              help="Exit after this many seconds without a request (default: 4 hours; 0 = never).")
def capture_serve(port: int | None, idle_timeout: float | None) -> None:
    """Run the capture service in the foreground (what `openshard capture start` spawns detached)."""
    from openshard.adapters.claude_capture_service import IDLE_TIMEOUT_SECONDS, serve

    code = serve(port=port, idle_timeout=IDLE_TIMEOUT_SECONDS if idle_timeout is None else idle_timeout)
    raise SystemExit(code)
