"""``openshard setup``, ``init`` and ``connect``: getting a machine and a repository ready."""

import datetime
import json
from pathlib import Path

import click

from openshard import __version__
from openshard.adapters import agent_commit_trailer as _commit_trailers
from openshard.cli.setup_everywhere import run_from_setup as run_everywhere
from openshard.cli.setup_everywhere import setup_options
from openshard.cli.setup_output import configured_agent_names as _configured_agent_names
from openshard.cli.setup_output import render_components as _render_setup_components
from openshard.cli.shared import _machine_envelope, _telemetry_command
from openshard.cli.sync_cmd import _store_platform_link
from openshard.cli.telemetry_cmd import _telemetry_after_setup, _telemetry_status_for_agents
from openshard.config.settings import (
    find_config_path,
    get_onboarding,
    load_config_safe,
    save_config,
)


def _current_state() -> dict:
    """Build the shared onboarding state from the current on-disk config."""
    from openshard.config import onboarding as ob

    config, valid, path = load_config_safe()
    return ob.build_state(
        version=__version__,
        config_found=path is not None,
        config_path=path,
        config_valid=valid,
        onboarding=get_onboarding(config),
    )


def _echo_warnings_next_steps(state: dict) -> None:
    warnings = state.get("warnings") or []
    next_steps = state.get("next_steps") or []
    if warnings:
        click.echo("\nWarnings:")
        for w in warnings:
            click.echo(f"  ! {w}")
    if next_steps:
        click.echo("\nNext steps:")
        for s in next_steps:
            click.echo(f"  - {s}")


@click.command("setup")
@setup_options
@_telemetry_command("setup")
def setup_cmd(ctx: click.Context, as_agent: bool, as_json: bool, assume_yes: bool, repo_path: Path | None,
              repo_level: bool, dry_run: bool, agents: str | None, no_commit_trailers: bool = False,
              include: tuple[str, ...] = (), **everywhere) -> None:
    """Configure local capture for detected agents in this repository.

    Repeat --include to add agents without a shell command. Existing
    settings are preserved. Use --agent for a read-only status snapshot.
    """
    from openshard.config import onboarding as ob

    if everywhere.pop("everywhere", False):
        conflicting = bool(as_agent or as_json or repo_level or dry_run or include or agents or
                           no_commit_trailers or repo_path or assume_yes)
        return run_everywhere(ctx, conflicting=conflicting, **everywhere)
    if any(everywhere.values()):
        raise click.UsageError("Plugin options require --everywhere.")
    if include and (repo_level or as_agent or dry_run):
        raise click.UsageError("--include requires local setup and cannot be combined with --repo, --agent or --dry-run.")
    if repo_level:
        from openshard.adapters.repo_setup import run_cli
        raise SystemExit(run_cli(repo_path, agents, dry_run, click.echo))
    if as_agent:
        # Machine-readable path: no interactive UI, no configuration writes.
        state = _current_state()
        keys_present = ob.api_key_present()
        detected_providers = [p for p, present in keys_present.items() if present]
        # Clearer, additive fields. provider_route/provider are kept for back-compat.
        selected_route = state.get("provider_route") or "demo"
        selected_provider = state.get("provider") or "none"
        available_routes = [*detected_providers, "demo"]
        # Surface a next action when a provider key exists but the route is demo/skip.
        recommended_next_action = None
        if detected_providers and selected_route in ("demo", "skip"):
            recommended_next_action = (
                f"Run `openshard setup` to switch from demo to {detected_providers[0]}."
            )
        from openshard.adapters.agent_setup import detect_agent_integrations
        from openshard.adapters.claude_mcp_install import find_repo_root
        from openshard.adapters.claude_setup import detect_claude_integration

        _root = find_repo_root(repo_path)
        claude_status = detect_claude_integration(_root)
        agent_statuses = detect_agent_integrations(
            _root, service_port=claude_status.capture_service.get("port") if claude_status.capture_service.get("running") else None,
        )
        payload = {
            "mode": "agent",
            "interactive": False,
            "repo_detected": ob.detect_git_repo(),
            "config_found": state["config_found"],
            "onboarding_completed": not ob.is_first_run(),
            "recommended_executor": state.get("executor") or "native",
            "detected_providers": detected_providers,
            "available_routes": available_routes,
            "selected_route": selected_route,
            "selected_provider": selected_provider,
            "recommended_next_action": recommended_next_action,
            "provider_route": state.get("provider_route"),
            "provider": state.get("provider"),
            "safety_profile": state.get("safety_profile"),
            "receipts": {
                "enabled": True,
                "storage": ".openshard/",
            },
            "claude_code": claude_status.to_dict(),
            "codex": agent_statuses["codex"].to_dict(),
            "opencode": agent_statuses["opencode"].to_dict(),
            "cursor": agent_statuses["cursor"].to_dict(),
            "antigravity": agent_statuses["antigravity"].to_dict(),
            "grok_build": agent_statuses["grok_build"].to_dict(),
            "hermes": agent_statuses["hermes"].to_dict(),
            **{key: agent_statuses[key].to_dict() for key in ("goose", "deep_agents", "pi", "devin")},
            "telemetry": _telemetry_status_for_agents(),
            "next_actions": [
                "openshard env --json",
                'openshard run "explain this repo"',
                "openshard last --json",
            ],
        }
        click.echo(json.dumps(payload, indent=2))
        return

    # Real setup: offer the provider onboarding wizard first (unchanged UX),
    # then configure Claude Code capture -- this is the part PR8 adds so a
    # new user never needs to discover `mcp install claude` on their own.
    from openshard.cli.ui.onboarding import _should_run_onboarding, run_onboarding_flow

    if not assume_yes and _should_run_onboarding():
        run_onboarding_flow()

    from openshard.adapters.claude_setup import run_setup

    result = run_setup(repo_path=repo_path, include=tuple(name.replace("-", "_") for name in include))
    _commit_trailers.opt_out_from_setup(result, no_commit_trailers)
    _after_setup(result)

    if as_json:
        click.echo(json.dumps({**result.to_dict(), "telemetry": _telemetry_status_for_agents()}, indent=2))
        if result.readiness == "not_ready":
            raise SystemExit(1)
        return

    from openshard.cli.setup_output import render_setup_result

    render_setup_result(result)
    if result.readiness == "not_ready":
        raise SystemExit(1)


def _after_setup(result) -> None:
    """What every setup path does once ``run_setup`` has run (``openshard setup`` and ``openshard connect``).

    Setup has run, so basic telemetry defaults on now (before this command's
    own events are recorded): a person sees the notice in the output
    rendered afterwards, and an agent gets the same notice in the JSON result
    (``_telemetry_status_for_agents``) with an instruction to show it to its
    owner. A decision already made is never overridden, and nothing is
    recorded while OPENSHARD_TELEMETRY=off, DO_NOT_TRACK or a CI variable is
    set. Then the ``setup.completed`` event. Never raises.
    """
    _commit_trailers.apply_to_setup(result)  # mark agent commits by default (docs/commit-trailers.md)
    try:
        from openshard.telemetry.state import consent_after_notice

        consent_after_notice(source="setup")
    except Exception:
        pass
    _telemetry_after_setup(result)


def _display_next_steps(result) -> list[str]:
    from openshard.adapters.claude_setup import display_next_steps

    return display_next_steps(result)



_LINK_CHECK_LABELS = {
    "ok": "verified (the Platform accepted this key for the organisation)",
    "unauthorized": "NOT verified: the Platform rejected the API key (401)",
    "forbidden": "NOT verified: this key may not access that organisation (403)",
    "not_found": "NOT verified: the organisation was not found at this endpoint (404)",
    "unavailable": "NOT verified: the Platform could not be reached or gave no usable answer",
}


@click.command("connect")
@click.option("--endpoint", default=None, help="Platform base URL, e.g. https://api.openshard.dev")
@click.option("--org", "organisation_id", default=None, help="Organisation id (UUID) the receipts belong to.")
@click.option("--api-key", "api_key", default=None,
              help="Organisation API key (osk_...). Omit to be prompted without echo.")
@click.option(
    "--repo-path", "repo_path", type=click.Path(exists=True, file_okay=False, path_type=Path), default=None,
    help="Repository to configure agent capture for (default: current directory).",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@_telemetry_command("connect")
def connect_cmd(endpoint: str | None, organisation_id: str | None, api_key: str | None,
                repo_path: Path | None, as_json: bool) -> None:
    """Connect to Openshard Platform and set up agent capture: the one command before a first Receipt.

    Stores the Platform link exactly as `openshard sync connect` does
    (~/.openshard/platform.json, mode 0600, never in a repository), checks
    that the Platform accepts that key for the organisation, then configures
    capture for every supported coding agent installed on this machine
    exactly as `openshard setup` does (Claude Code MCP + hooks, Codex hooks,
    OpenCode, Grok Build, ...). Reports what is connected and ready, and what to
    do next. Safe to re-run: with no --endpoint/--org it re-checks the link
    already stored (or OPENSHARD_PLATFORM_* variables) and leaves agents that
    are already configured untouched. Nothing is sent by this command.
    """
    from openshard.sync.config import resolve_link

    # The link: store a new one, or reuse what is already there.
    stored = False
    if endpoint is not None or organisation_id is not None:
        if endpoint is None or organisation_id is None:
            raise click.UsageError("--endpoint and --org go together (omit both to re-check the stored link).")
        if api_key is None:
            api_key = click.prompt("API key (osk_...)", hide_input=True)
        link = _store_platform_link(endpoint, organisation_id, api_key)
        stored = True
    else:
        if api_key is not None:
            raise click.UsageError("--api-key needs --endpoint and --org as well.")
        link = resolve_link()
        if link is None:
            raise click.UsageError(
                "No Platform link stored yet. Run `openshard connect --endpoint <url> --org <uuid>` "
                "(you will be asked for the API key without echo)."
            )

    _finish_connect(link, stored, repo_path=repo_path, as_json=as_json)


def _finish_connect(link, stored: bool, *, repo_path: Path | None, as_json: bool,
                    command: str = "connect", extra: dict | None = None) -> None:
    """Verify a link and set up agent capture: what `connect` and `login` do once a link exists."""
    from openshard.adapters.claude_setup import run_setup
    from openshard.sync import transport as sync_transport
    from openshard.sync.capabilities import check_link
    from openshard.sync.config import SOURCE_ENV

    # Verify it with the same authenticated read receipt sync uses.
    check = check_link(link)
    if check.ok:
        sync_transport.clear_backoff()  # a link that works now deserves a fresh attempt

    # Agent capture, through the same installers and the same post-setup
    #    lifecycle as `openshard setup` (telemetry notice/consent and the
    #    setup.completed event). The provider onboarding wizard stays with
    #    `openshard setup`: this command only connects and captures.
    result = run_setup(repo_path=repo_path)
    _after_setup(result)

    ready = check.ok and result.readiness != "not_ready"
    next_steps = _connect_next_steps(link, check, result)
    if as_json:
        click.echo(json.dumps(_machine_envelope(
            command, "ok" if ready else "incomplete",
            warnings=list(result.next_steps),
            connected=check.ok,
            link={**link.to_public_dict(), "stored_now": stored},
            verification=check.to_dict(),
            setup=result.to_dict(),
            telemetry=_telemetry_status_for_agents(),
            next_steps=next_steps,
            **(extra or {}),
        ), indent=2))
    else:
        _render_connect_result(link, stored, check, result, next_steps, source_env=(link.source == SOURCE_ENV))
    if not ready:
        raise SystemExit(1)


def _connect_next_steps(link, check, result) -> list[str]:
    """What to do next after `openshard connect`, from what was actually established."""
    steps: list[str] = []
    if not check.ok:
        if check.kind == "unavailable":
            steps.append(f"Check that {link.endpoint} is reachable from this machine, then run `openshard connect` again.")
        else:
            steps.append("Re-run `openshard connect --endpoint <url> --org <uuid>` with the right endpoint, "
                         "organisation id and API key (or `openshard sync disconnect` to forget this link).")
    if result.readiness == "not_ready":
        steps.extend(_display_next_steps(result))
    else:
        names = _configured_agent_names(result)
        steps.append(f"Open {' or '.join(names)} in this repository and complete a normal coding task.")
        steps.append("Run `openshard last` to see the captured Receipt.")
        if check.ok:
            steps.append("Receipts sync to the Platform in the background while the capture service runs; "
                         "`openshard sync now` sends them immediately and `openshard sync status` shows what was sent.")
    return steps


def _render_connect_result(link, stored: bool, check, result, next_steps: list[str], *, source_env: bool) -> None:
    from openshard.sync.config import CONFIG_FILENAME

    click.echo("\nOpenshard connect\n")
    click.echo(f"  Platform:      {link.endpoint}")
    click.echo(f"  Organisation:  {link.organisation_id}")
    where = "from OPENSHARD_PLATFORM_* environment variables" if source_env else (
        f"{'stored' if stored else 'already stored'} in ~/.openshard/{CONFIG_FILENAME}"
    )
    click.echo(f"  API key:       {link.key_prefix}  ({where})")
    click.echo(f"  Link check:    {_LINK_CHECK_LABELS.get(check.kind, check.kind)}")
    click.echo("")
    _render_setup_components(result)
    click.echo("")
    names = _configured_agent_names(result)
    if check.ok and result.readiness == "ready":
        click.echo(f"Connected and ready. Use {', '.join(names)} normally in this repository.")
    elif check.ok and result.readiness == "ready_partial":
        click.echo(f"Connected and ready, with limitations (see below). Use {', '.join(names)} normally; "
                   "Receipts are still recorded.")
    elif check.ok:
        click.echo("Connected, but no coding agent is configured for capture yet.")
    elif result.readiness != "not_ready":
        click.echo(f"Not connected: the Platform link could not be verified, so nothing will sync. "
                   f"{', '.join(names)} capture is configured and Receipts are recorded locally.")
    else:
        click.echo("Not connected, and no coding agent is configured for capture yet.")
    click.echo("\nNext steps:")
    for i, step in enumerate(next_steps, 1):
        click.echo(f"  {i}. {step}")
    if result.readiness == "ready_partial":
        for step in _display_next_steps(result):
            click.echo(f"  ! {step}")


@click.command()
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@click.option("--yes", "-y", "assume_yes", is_flag=True, default=False,
              help="Non-interactive: apply defaults/flags without prompting.")
@click.option("--mode", "mode", default=None, help="Usage mode (see options).")
@click.option("--provider", "provider", default=None, help="Provider preference (see options).")
@click.option("--model-mode", "model_mode", default=None, help="Model mode (see options).")
@click.option("--output-mode", "output_mode", default=None, help="Output mode (see options).")
@click.option("--force", is_flag=True, default=False, help="Overwrite existing onboarding without prompting.")
def init(as_json: bool, assume_yes: bool, mode: str | None, provider: str | None,
         model_mode: str | None, output_mode: str | None, force: bool) -> None:
    """Set OpenShard's onboarding preferences (mode/provider/model-mode/output-mode).

    Kept for compatibility and scripting. New users should run `openshard
    setup` instead -- it covers this same onboarding step plus coding-agent
    capture configuration in one command.
    """
    from openshard.config import onboarding as ob

    mode_keys = [k for k, _, _ in ob.MODES]
    provider_keys = [k for k, _, _ in ob.PROVIDERS]
    model_mode_keys = [k for k, _, _ in ob.MODEL_MODES]
    output_mode_keys = [k for k, _, _ in ob.OUTPUT_MODES]

    def _validate(name: str, value: str | None, allowed: list[str]) -> None:
        if value is not None and value not in allowed:
            raise click.BadParameter(
                f"'{value}' is not a valid {name}. Choose from: {', '.join(allowed)}.",
            )

    _validate("mode", mode, mode_keys)
    _validate("provider", provider, provider_keys)
    _validate("model-mode", model_mode, model_mode_keys)
    _validate("output-mode", output_mode, output_mode_keys)

    # --json without --yes: read-only discovery. Never writes.
    if as_json and not assume_yes:
        payload = {"options": ob.options_catalog(), "state": _current_state()}
        click.echo(json.dumps(payload, indent=2))
        return

    def _prompt(label: str, items: list[tuple[str, str, str]], default: str) -> str:
        click.echo(f"\n{label}:")
        for key, opt_label, desc in items:
            click.echo(f"  {key:<16} {opt_label} — {desc}")
        keys = [k for k, _, _ in items]
        return click.prompt("  Choice", type=click.Choice(keys), default=default,
                            show_choices=False)

    if assume_yes:
        sel_mode = mode or ("native" if ob.any_api_key_present() else "local_only")
        sel_provider = provider or ob.default_provider()
        sel_model_mode = model_mode or "balanced"
        sel_output_mode = output_mode or "human"
    else:
        sel_mode = mode or _prompt("Usage mode", ob.MODES,
                                   "native" if ob.any_api_key_present() else "local_only")
        sel_provider = provider or _prompt("Provider", ob.PROVIDERS, ob.default_provider())
        sel_model_mode = model_mode or _prompt("Model mode", ob.MODEL_MODES, "balanced")
        sel_output_mode = output_mode or _prompt("Output mode", ob.OUTPUT_MODES, "human")

        click.echo("\nSafety:")
        for note in ob.SAFETY_NOTES:
            click.echo(f"  - {note}")

    existing = find_config_path()
    overwrite_warning = None
    if existing is not None and not force:
        if assume_yes:
            overwrite_warning = (
                "Existing config found; onboarding settings were replaced "
                "(model settings preserved)."
            )
        else:
            if not click.confirm(
                "\nConfig already exists. Overwrite onboarding settings? "
                "(existing model settings are preserved)",
                default=True,
            ):
                click.echo("Aborted; no changes made.")
                return

    onboarding_block = {
        "schema_version": ob.SCHEMA_VERSION,
        "mode": sel_mode,
        "provider": sel_provider,
        "model_mode": sel_model_mode,
        "output_mode": sel_output_mode,
        "completed_at": datetime.datetime.now(datetime.UTC).isoformat(),
    }

    # Merge over the full loaded base so model_tiers and friends are preserved.
    base = load_config_safe()[0]
    base["onboarding"] = onboarding_block
    written_path = save_config(base)

    config, valid, _ = load_config_safe()
    state = ob.build_state(
        version=__version__,
        config_found=True,
        config_path=written_path,
        config_valid=valid,
        onboarding=get_onboarding(config),
    )
    if overwrite_warning:
        state["warnings"].insert(0, overwrite_warning)

    if as_json:
        click.echo(json.dumps(state, indent=2))
        return

    click.echo(f"\nWrote {state['config_path_display']}")
    click.echo(f"  mode:        {sel_mode}")
    click.echo(f"  provider:    {sel_provider}")
    click.echo(f"  model_mode:  {sel_model_mode}")
    click.echo(f"  output_mode: {sel_output_mode}")
    _echo_warnings_next_steps(state)
