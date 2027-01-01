"""``openshard doctor``: is everything set up and recording, and if not, what to do."""

import json
from pathlib import Path

import click

from openshard.adapters import agent_commit_trailer as _commit_trailers
from openshard.cli.capture_cmd import _foreign_capture_service_detail, _stale_capture_service_detail
from openshard.cli.setup_cmd import _current_state, _echo_warnings_next_steps
from openshard.cli.setup_output import devin_cloud_info
from openshard.cli.shared import _telemetry_command
from openshard.cli.telemetry_cmd import _telemetry_status


@click.command()
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@click.option(
    "--repo-path",
    "repo_path",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Repository to check Claude Code integration for (default: current directory).",
)
@_telemetry_command("doctor")
def doctor(as_json: bool, repo_path: Path | None) -> None:
    """Diagnose Openshard configuration and setup state, including Claude Code integration."""
    from openshard.adapters.claude_mcp_install import find_repo_root
    from openshard.adapters.claude_setup import HISTORY_RELPATH, detect_claude_integration
    from openshard.adapters.claude_setup import history_writable as check_history_writable
    from openshard.config import onboarding as ob

    state = _current_state()
    state["git_repo"] = ob.detect_git_repo()

    from openshard.adapters.agent_setup import (
        agent_label,
        detect_agent_integrations,
    )
    from openshard.cli import signing_cmd as _signing
    root = find_repo_root(repo_path)
    base_dir = root if root is not None else (repo_path or Path.cwd())
    claude_status = detect_claude_integration(root)
    history_writable = check_history_writable(base_dir)
    claude_dict = claude_status.to_dict()
    claude_dict["history_writable"] = history_writable
    from openshard.adapters import claude_hook_health as _hook_health
    claude_dict["hook_health"] = hook_health = _hook_health.check_claude_hooks(root)
    state["claude_code"] = claude_dict
    # PR12: Codex / OpenCode are reported independently -- none of the
    # three agents is required for Openshard to be "ready"; each is ready
    # on its own terms and all share one capture service.
    service_running = bool(claude_status.capture_service.get("running"))
    # A service that is not this installation's (see service_status) is not
    # the one the agents' hooks and plugins should target.
    service_foreign = claude_status.capture_service.get("credential") in ("refused", "unknown")
    service_port = claude_status.capture_service.get("port") if service_running and not service_foreign else None
    agent_statuses = detect_agent_integrations(root, service_port=service_port)
    for key, status in agent_statuses.items():
        state[key] = status.to_dict()
    state.update(devin_cloud_info(root, agent_statuses.get("devin")))
    state["telemetry"] = telemetry = _telemetry_status()
    state["receipt_signing"] = signing = _signing.doctor_state(base_dir)
    from openshard.util.trouble import recent_trouble
    state["trouble"] = trouble = recent_trouble()
    state["commit_trailers"] = (trailers := _commit_trailers.commit_hook_status(root)).to_dict()
    if as_json:
        click.echo(json.dumps(state, indent=2))
        return

    click.echo("\nOpenshard Doctor\n")
    click.echo(f"  version:      {state['openshard_version']}")
    click.echo(f"  config found: {'yes' if state['config_found'] else 'no'}")
    click.echo(f"  config path:  {state['config_path_display'] or '-'}")
    click.echo(f"  config valid: {'yes' if state['config_valid'] else 'no'}")
    click.echo(f"  git repo:     {'yes' if state['git_repo'] else 'no'}")
    click.echo(f"  telemetry:    {'on' if telemetry.get('enabled') else 'off'} ({telemetry.get('reason')})")
    click.echo("\n  Onboarding:")
    click.echo(f"    output_mode: {state['output_mode'] or '-'}")
    _echo_warnings_next_steps(state)

    # Claude Code hooks fail open: installed hooks that are switched off or
    # point at a missing command capture nothing, so they are not "ok".
    hooks_ok = bool(claude_status.hook_events_installed) and not claude_status.hook_events_missing and not hook_health.get("blocked")
    hooks_detail = claude_status.hooks_settings_error or hook_health.get("blocked") or "not configured"
    if hooks_ok and claude_status.hooks_need_upgrade:
        hooks_ok = False
        if claude_status.hooks_auth_state in ("missing", "stale"):
            hooks_detail = (
                "hooks carry no valid capture credential (they are refused by the service); "
                "run `openshard setup` or start a new Claude Code session to upgrade them"
            )
        else:
            hooks_detail = "older hook configuration; run `openshard setup` to switch to the fast capture path"
    service_ok = bool(claude_status.capture_service.get("running"))
    if service_ok and service_foreign:
        service_ok = False
        service_detail = _foreign_capture_service_detail(claude_status.capture_service)
    elif service_ok and claude_status.capture_service.get("stale_version"):
        service_ok = False
        service_detail = _stale_capture_service_detail(claude_status.capture_service)
    elif service_ok and claude_status.capture_port_mismatch:
        service_ok = False
        service_detail = (
            f"hooks target port {claude_status.hooks_port} but the service listens on "
            f"{claude_status.capture_service.get('port')}; run `openshard setup`"
        )
    else:
        service_detail = (
            f"running on 127.0.0.1:{claude_status.capture_service.get('port')}" if service_ok
            else "not running; it starts automatically at the next Claude Code session (`openshard capture start`)"
        )
    checks: list[tuple[str, bool, str]] = [
        ("Repository", root is not None, "not a git repository"),
        ("Local history", history_writable, f"{HISTORY_RELPATH.as_posix()} is not writable"),
        ("Claude Code", claude_status.claude_cli.available, "CLI not found on PATH"),
        *_mcp_rows(claude_status),
        ("Auto-capture hooks", hooks_ok, hooks_detail),
        *_hook_health.doctor_rows(hook_health),
        ("Capture service", service_ok, service_detail),
        (
            "Receipt enrichment",
            claude_status.statusline_state == "openshard",
            claude_status.hooks_settings_error or (
                "custom status line present" if claude_status.statusline_state == "custom" else "not configured"
            ),
        ),
        *_commit_trailers.doctor_rows(trailers),
    ]
    # Installed hooks are structural evidence only; a recorded session is
    # proof of delivery. Surface that as its own line rather than letting the
    # green hook and service lines imply capture works.
    claude_unverified = hooks_ok and claude_status.capture_observed is not True
    if hooks_ok:
        checks.append((
            "Capture verified", claude_status.capture_observed is True,
            _capture_unverified_detail("claude_code", "Claude Code"),
        ))
    click.echo("\nClaude Code\n")
    for label, ok, detail in checks:
        mark = "✓" if ok else "✗"
        suffix = "" if ok else f" ({detail})"
        click.echo(f"  {mark} {label}{suffix}")

    core_ready = (
        root is not None and history_writable and claude_status.claude_cli.available
        and hooks_ok
    )
    fully_ready = core_ready and claude_status.statusline_state == "openshard"

    ready_agents: list[str] = []
    limited_agents: list[str] = []
    unverified_agents: list[str] = []
    if fully_ready and claude_unverified:
        unverified_agents.append("Claude Code")
    elif fully_ready:
        ready_agents.append("Claude Code")
    elif core_ready:
        limited_agents.append("Claude Code")
    service_detail_shared = (
        _foreign_capture_service_detail(claude_status.capture_service) if service_foreign
        else f"running on 127.0.0.1:{claude_status.capture_service.get('port')}" if service_running
        else "not running; it starts automatically at the next session (`openshard capture start`)"
    )
    for key, status in _worth_showing(agent_statuses).items():
        label = agent_label(key)
        integration_label = (
            "Capture plugin" if key == "opencode" else "Auto-capture hooks"
        )
        cli_detail = _AGENT_CLI_MISSING_DETAIL.get(key, "CLI not found on PATH")
        integration_ok = status.configured
        integration_detail = status.detail
        if status.state == "openshard" and status.capture_port_mismatch:
            integration_detail = (
                f"plugin targets port {status.port} but the service listens on "
                f"{claude_status.capture_service.get('port')}; run `openshard setup`"
            )
        agent_checks: list[tuple[str, bool, str]] = [
            ("Repository", root is not None, "not a git repository"),
            ("Local history", history_writable, f"{HISTORY_RELPATH.as_posix()} is not writable"),
            (label, status.cli_available, cli_detail),
            (integration_label, integration_ok, integration_detail),
            ("Capture service", service_running and not service_foreign, service_detail_shared),
        ]
        # A valid plugin or hook file is not proof capture works: the plugin
        # can fail to load, the hook command can fail to run, and neither
        # leaves a trace. Only an actually-recorded session is proof, so that
        # is its own line rather than letting the configured line imply it.
        agent_unverified = False
        if integration_ok:
            if status.capture_observed is True:
                agent_checks.append(("Capture verified", True, ""))
            else:
                agent_unverified = True
                agent_checks.append(("Capture verified", False, status.trust_blocker
                                     or status.capture_unverified_reason
                                     or _capture_unverified_detail(key, label)))
        _echo_agent_doctor_block(label, agent_checks, status.trust_blocker)
        if root is not None and history_writable and status.cli_available and integration_ok:
            if agent_unverified:
                unverified_agents.append(label)
            else:
                ready_agents.append(label)

    _echo_devin_cloud(state.get("devin_cloud"))
    _signing.echo_doctor_block(signing)
    _echo_trouble(trouble)
    _echo_readiness(ready_agents, limited_agents, unverified_agents)


def _echo_readiness(ready_agents: list[str], limited_agents: list[str], unverified_agents: list[str]) -> None:
    if ready_agents and not limited_agents:
        click.echo(f"Ready -- use {', '.join(ready_agents)} normally.")
    elif ready_agents or limited_agents:
        names = ", ".join(ready_agents + limited_agents)
        click.echo(f"Ready, with limited receipts -- use {names} normally. Run `openshard setup` for details.")
    elif not unverified_agents:
        click.echo("Not ready -- run `openshard setup` to configure capture for the coding agents you use.")
    if unverified_agents:
        click.echo(
            f"Configured but unverified: {', '.join(unverified_agents)} -- the integration is installed but "
            "capture is not verified in this repository yet. Run one session, then `openshard last`; "
            "if nothing is captured, the agent's block above says what to check."
        )
    click.echo("")


def _mcp_rows(claude_status) -> list[tuple[str, bool, str]]:
    """MCP is optional, and no Receipt needs it: shown when set up, never as a failure when not."""
    return [("MCP", True, "")] if claude_status.mcp_configured else []


def _echo_devin_cloud(info: dict | None) -> None:
    if info:
        click.echo("\nDevin cloud\n")
        observed = "observed (CLI or cloud)" if info["devin_receipt_observed"] else "not observed"
        click.echo(f"  Devin Receipt in this checkout: {observed}")
        click.echo(f"  {info['guidance']}")


def _worth_showing(statuses: dict) -> dict:
    """Leave out the newest agents where they are not used: a block of red marks would say nothing."""
    from openshard.adapters.more_agent_hooks_install import HOOK_FILES

    return {k: s for k, s in statuses.items() if not (k in HOOK_FILES and s.state == "absent" and not s.cli_available)}


# What doctor says when an agent's CLI is not on PATH (Claude Code has its own line).
_AGENT_CLI_MISSING_DETAIL: dict[str, str] = {
    "cursor": "not found on PATH (`cursor` / `cursor-agent`); `openshard capture install cursor` still works",
    "antigravity": "not found on PATH (`agy` / `antigravity`); `openshard capture install antigravity` still works",
    "grok_build": "not found on PATH (`grok`); `openshard capture install grok-build` still works",
    "hermes": "not found on PATH (`hermes`); `openshard capture install hermes` still works",
}

# Why a configured integration may still deliver nothing, per agent: the
# detail doctor shows next to a red "Capture verified" line.
_CAPTURE_UNVERIFIED_WHY: dict[str, str] = {
    "claude_code": (
        "if a completed session records nothing, check `openshard capture status` for refused "
        "requests, that `openshard` is on the PATH of the shell that runs `claude`, and that Claude Code "
        "does not say this folder's hooks are ignored because it is not trusted"
    ),
    "opencode": "if a completed session records nothing, OpenCode is not loading the plugin",
    "grok_build": (
        "Grok Build skips project hooks until the folder is trusted: `/hooks-trust` inside Grok Build, "
        "or launch with `--trust`"
    ),
    "goose": "if a completed session records nothing, check that `openshard` is on the PATH Goose runs with",
    "deep_agents": (
        "Deep Agents Code skips a project's hooks until the folder is trusted: accept its prompt, "
        "or pass `--trust-project-hooks`"
    ),
    "pi": "Pi skips a project's extensions until the folder is trusted: accept its prompt, or pass `--approve`",
    "devin": "live Devin CLI capture is unverified; project hooks do not configure cloud plugins",
    "droid": "if a completed session records nothing, check that Droid trusts the folder and `openshard` is on its PATH",
    "muse_code": (
        "Muse Code skips a project's hooks until the folder is trusted: accept its prompt, "
        "or pass `--trust-workspace` to `muse exec`"
    ),
    "hermes": "if a completed session records nothing, Hermes has not approved the hooks or runs in safe mode",
}


def _echo_trouble(rows: list[dict]) -> None:
    """Work that failed in the background this week. Nothing at all when nothing did."""
    from openshard.util.trouble import trouble_lines

    if not rows:
        return
    click.echo("\nFailed in the background (last 7 days)\n")
    for line in trouble_lines(rows)[:10]:
        click.echo(f"  ! {line}")
    click.echo("\n  Openshard kept going and will try again. If a Receipt is missing, "
               "run `openshard sync now` and send us these lines.")


def _echo_agent_doctor_block(label: str, checks: list[tuple[str, bool, str]], blocker: str | None) -> None:
    """One agent's doctor block, plus what stops it capturing now when an earlier capture hides that."""
    click.echo(f"\n{label}\n")
    for check_label, ok, detail in checks:
        mark = "✓" if ok else "✗"
        suffix = "" if ok else f" ({detail})"
        click.echo(f"  {mark} {check_label}{suffix}")
    if blocker and not any(blocker == detail for _, _, detail in checks):
        click.echo(f"  ! {blocker}")


def _capture_unverified_detail(key: str, label: str) -> str:
    why = _CAPTURE_UNVERIFIED_WHY.get(key) or (
        f"if a completed session records nothing, the hook command `openshard hooks {key.replace('_', '-')}` "
        f"did not run: check that `openshard` is on the PATH of the process that launches {label}"
    )
    return f"no {label} session captured in this repository yet; run one to verify ({why})"
