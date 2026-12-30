"""``openshard telemetry``, and the telemetry lines that setup, doctor and history share."""

import json

import click

from openshard.cli.shared import _telemetry_command


def _telemetry_emit(event_type: str, **properties) -> None:
    """``telemetry.emit`` guarded against an import failure as well. Never raises."""
    try:
        from openshard.telemetry import emit

        emit(event_type, **properties)
    except Exception:
        pass


def _telemetry_status() -> dict:
    try:
        from openshard.telemetry.client import status

        return status()
    except Exception:
        return {"enabled": False, "reason": "unavailable", "consent": "unset"}


def _telemetry_line(status: dict) -> str:
    """The one-line consent statement shown by ``openshard setup``/``doctor``."""
    if status.get("enabled"):
        return (
            "on — privacy-safe usage & reliability data only (counts, versions,\n"
            "                 timings, error categories). Never code, prompts, file names,\n"
            "                 repo names or receipts. Richer development data: off.\n"
            "                 Turn off any time: openshard telemetry off"
        )
    return f"off ({status.get('reason', 'off')})"


def _telemetry_status_for_agents() -> dict:
    """``_telemetry_status`` plus the human notice a machine-readable setup must surface.

    ``openshard setup --json`` / ``--agent`` are read by an agent, not a
    person, so the result carries the same notice a person would have seen
    and tells the agent to show it to its owner.
    """
    from openshard.telemetry.state import AGENT_NOTICE_INSTRUCTION, PRIVACY_NOTICE

    return {
        **_telemetry_status(),
        "privacy_notice": PRIVACY_NOTICE,
        "agent_instruction": AGENT_NOTICE_INSTRUCTION,
    }


def _telemetry_after_setup(result) -> None:
    """``setup.completed`` telemetry: which agents, whether MCP/capture worked. Never raises."""
    try:
        service = result.capture_service or {}
        service_state = str(service.get("state") or "")
        _telemetry_emit(
            "setup.completed",
            agents=[a for a in result.configured_agents() if a in ("claude_code", "codex", "opencode", "cursor", "antigravity", "hermes", "grok_build", "goose", "deep_agents", "pi", "devin", "droid", "muse_code")],
            mcp=bool(result.mcp is not None and result.mcp.status in ("installed", "updated", "already_installed")),
            capture_service=(
                "ok" if service_state in ("running", "started", "restarted", "restart_failed")
                else "disabled" if service_state == "disabled" else "failed"
            ),
            result="ok" if result.readiness != "not_ready" else "error",
            error_category=None if result.readiness != "not_ready" else "unknown",
        )
    except Exception:
        pass


@click.group("telemetry")
def telemetry_group() -> None:
    """"Help improve OpenShard": privacy-safe usage and reliability data (docs/telemetry.md).

    Basic telemetry is on by default after `openshard setup` (a person sees
    the notice; `--json`/`--agent` results carry it for the agent to show
    its owner). What is sent is a closed schema of counts, versions,
    timings and category values -- never code, prompts, file names,
    repository names, secrets or receipt contents. Richer development data
    is a separate future level and stays off. `openshard telemetry sample` shows the exact queued
    events; `off` stops it; OPENSHARD_TELEMETRY=off, DO_NOT_TRACK=1, a CI
    environment, or `telemetry: {enabled: false}` in a repository's
    .openshard/config.yml also stop it.
    """


def _render_telemetry_status(doc: dict) -> None:
    click.echo(f"Help improve OpenShard: {'on' if doc.get('enabled') else 'off'} ({doc.get('reason')})")
    click.echo(f"  preference:      {doc.get('consent')}"
               + (f" (set by {doc.get('consent_source')} at {doc.get('consent_decided_at')})"
                  if doc.get("consent_decided_at") else ""))
    click.echo(f"  installation id: {doc.get('installation_id') or '(none yet)'}")
    click.echo(f"  endpoint:        {doc.get('endpoint') or '(none: nothing is sent)'}")
    click.echo(f"  queued events:   {doc.get('queued', 0)}"
               + ("  (sending paused after a failure; retried later)" if doc.get("in_backoff") else ""))
    click.echo("  richer dev data: off (reserved; not collected)")
    click.echo("  never sent:      code, prompts, file names, repository names, secrets, receipt contents")
    click.echo("  change:          openshard telemetry on | off | reset | sample   (docs/telemetry.md)")


@telemetry_group.command("status")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@_telemetry_command("telemetry.status")
def telemetry_status(as_json: bool) -> None:
    """Show whether privacy-safe usage data is being shared, and why or why not."""
    doc = _telemetry_status()
    if as_json:
        click.echo(json.dumps(doc, indent=2))
    else:
        _render_telemetry_status(doc)


@telemetry_group.command("on")
@_telemetry_command("telemetry.on")
def telemetry_on() -> None:
    """Turn "Help improve OpenShard" on for this user."""
    from openshard.telemetry.state import set_consent

    set_consent("on", source="cli")
    _render_telemetry_status(_telemetry_status())


@telemetry_group.command("off")
@_telemetry_command("telemetry.off")
def telemetry_off() -> None:
    """Turn "Help improve OpenShard" off for this user. Nothing is sent from then on."""
    from openshard.telemetry import queue as telemetry_queue
    from openshard.telemetry.state import set_consent

    set_consent("off", source="cli")
    telemetry_queue.clear()  # anything still queued is discarded, not sent later
    _render_telemetry_status(_telemetry_status())


@telemetry_group.command("reset")
@_telemetry_command("telemetry.reset")
def telemetry_reset() -> None:
    """Mint a new random installation id (consent is unchanged)."""
    from openshard.telemetry.state import reset_installation_id

    state = reset_installation_id()
    click.echo(f"New installation id: {state.installation_id}")


@telemetry_group.command("sample")
@click.option("--limit", default=20, type=click.IntRange(min=1, max=200), show_default=True,
              help="How many of the newest queued events to show.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@_telemetry_command("telemetry.sample")
def telemetry_sample(limit: int, as_json: bool) -> None:
    """Show the exact events waiting to be sent, verbatim -- what leaves this machine, nothing else."""
    from openshard.telemetry import queue as telemetry_queue

    events = telemetry_queue.peek(limit)
    if as_json:
        click.echo(json.dumps(events, indent=2))
        return
    if not events:
        click.echo("No events queued.")
        return
    for event in events:
        click.echo(json.dumps(event, sort_keys=True))
