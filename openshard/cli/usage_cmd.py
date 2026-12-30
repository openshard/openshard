"""``openshard usage``: a Receipt's token and cost evidence, and Cursor reconciliation."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import click

_EXIT_REFUSED = 1


def _history(limit: int | None = None) -> tuple[Path, list[dict]]:
    from openshard.cli.run_entries import load_run_entries
    from openshard.history.locate import locate_history

    loc = locate_history(with_identity=False)
    return loc.root, load_run_entries(loc.runs_path, limit)


def _select(entries: list[dict], ref: str | None) -> tuple[int, dict] | None:
    if not entries:
        return None
    if not ref:
        return len(entries) - 1, entries[-1]
    for i in range(len(entries) - 1, -1, -1):
        e = entries[i]
        if ref in (e.get("receipt_id"), e.get("shard_id"), e.get("run_id")):
            return i, e
    return None


def _read_json(path: str) -> object:
    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise click.ClickException(f"{path} is not JSON") from exc


def _fmt_count(value: object) -> str:
    return f"{value:,}" if isinstance(value, int) else "unknown"


def _dimension_note(block: dict[str, Any]) -> str:
    parts = [p for p in (block.get("status"), block.get("source"), block.get("surface")) if p]
    if block.get("complete") is False:
        parts.append("incomplete")
    return ", ".join(parts)


def render_usage(receipt_id: str | None, usage: dict[str, Any]) -> list[str]:
    from openshard.history.usage_evidence import usage_line

    tokens = usage.get("tokens") or {}
    cost = usage.get("cost") or {}
    model = usage.get("model") or {}
    lines = [f"Receipt  {receipt_id or 'not recorded'}", f"Usage    {usage_line(usage)}"]
    lines.append(f"Agent    {usage.get('agent') or 'unknown'}")
    if model.get("id"):
        lines.append(f"Model    {model['id']} ({model.get('source') or 'source not recorded'})")
    elif model.get("models"):
        lines.append(f"Models   {', '.join(model['models'])} (no single model)")
    else:
        lines.append("Model    unknown")
    if model.get("effort"):
        lines.append(f"Effort   {model['effort']} (reported by Codex)")
    if tokens.get("total") is not None:
        counts = " · ".join(
            f"{label} {_fmt_count(tokens.get(key))}"
            for key, label in (("input", "input"), ("output", "output"), ("cache_read", "cache read"),
                               ("cache_write", "cache write"), ("reasoning", "reasoning"), ("other", "other"))
            if tokens.get(key) is not None
        )
        lines.append(f"Tokens   {_fmt_count(tokens['total'])} total: {counts} [{_dimension_note(tokens)}]")
    else:
        lines.append(f"Tokens   unknown [{tokens.get('status') or 'unknown'}]")
    if cost.get("usd") is not None:
        line = f"Cost     ${cost['usd']:.4f} [{_dimension_note(cost)}]"
        if cost.get("model_cost_usd") is not None or cost.get("platform_fee_usd") is not None:
            line += (f" model ${cost.get('model_cost_usd') or 0:.4f}" if cost.get("model_cost_usd") is not None else "")
            line += (f" + Cursor Token Rate ${cost['platform_fee_usd']:.4f}"
                     if cost.get("platform_fee_usd") else "")
        lines.append(line)
        rate = cost.get("rate")
        if isinstance(rate, dict):
            lines.append(
                f"Rate     {rate.get('provider')}/{rate.get('model_id')} list rate as of {rate.get('pricing_version')}: "
                f"${rate.get('input_per_mtok')}/M input, ${rate.get('output_per_mtok')}/M output "
                "(an estimate, not a bill)"
            )
    else:
        lines.append(f"Cost     unknown [{cost.get('status') or 'unknown'}]")
    for item in usage.get("reconciled_by") or []:
        lines.append(f"Later    {item.get('attestation_id')} at {item.get('created_at')} from {item.get('surface')}")
    return lines


@click.group("usage")
def usage_group() -> None:
    """Token and cost evidence, coverage checks and usage reconciliation."""


@usage_group.command("show")
@click.option("--receipt", "receipt_ref", default=None, metavar="ID", help="receipt_id, shard_id or run_id (default: latest).")
@click.option("--json", "as_json", is_flag=True, default=False)
def usage_show(receipt_ref: str | None, as_json: bool) -> None:
    """What this Receipt's tokens and cost rest on: observed, reconciled, estimated or unknown."""
    from openshard.history.locate import locate_history
    from openshard.history.store import last_record_with_id, newest_record
    from openshard.history.usage_evidence import (
        effective_usage,
        load_usage_attestations,
        usage_attestations_for_entry,
    )

    loc = locate_history(with_identity=False)
    picked = last_record_with_id(loc.runs_path, receipt_ref) if receipt_ref else newest_record(loc.runs_path)
    if picked is None:
        raise click.ClickException("no matching Receipt in this repository's history")
    _, entry = picked
    atts = usage_attestations_for_entry(entry, load_usage_attestations(loc.root / ".openshard"))
    usage = effective_usage(entry, atts)
    rid = entry.get("receipt_id") if isinstance(entry.get("receipt_id"), str) else None
    if as_json:
        click.echo(json.dumps({"receipt_id": rid, "usage": usage}, indent=2))
        return
    for line in render_usage(rid, usage):
        click.echo(line)


@usage_group.command("account")
@click.option("--send", is_flag=True, help="Send the daily totals to your organisation's Spend tab.")
@click.option("--json", "as_json", is_flag=True, default=False)
def usage_account(send: bool, as_json: bool) -> None:
    """Tokens your whole ChatGPT account used each day, as Codex reports them.

    Every model and app on the account counts, not only work Openshard
    recorded. OpenAI names no model, task or price here, so none is shown and
    no Receipt changes. Nothing leaves this computer without --send, and then
    only dates and token counts.
    """
    import subprocess

    from openshard.adapters.codex_thread_usage import read_account_days

    try:
        days = read_account_days()
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    except (OSError, RecursionError, subprocess.SubprocessError) as exc:
        raise click.ClickException("Codex did not return readable usage.") from exc
    if send:
        _send_account_days(days)
    if as_json:
        click.echo(json.dumps({"days": days, "sent": send}, indent=2))
        return
    recent = days[-30:]
    click.echo(f"{sum(d['tokens'] for d in recent):,} tokens on {len(recent)} days, {recent[0]['date']} to {recent[-1]['date']}.")
    click.echo("Sent to your organisation." if send else "Not sent. Add --send to show it on the Spend tab.")


_NOT_CONNECTED = "This computer isn't connected to an organisation. Run `openshard login` first."


def _sync_link() -> Any:
    from openshard.sync.config import resolve_sync_link

    return resolve_sync_link()


def _check_sent(result: Any, what: str) -> None:
    from openshard.sync.transport import KIND_UNSUPPORTED

    if result.kind == KIND_UNSUPPORTED:
        raise click.ClickException(f"Your organisation's Openshard can't take account {what} yet. Nothing was saved.")
    if not result.accepted:
        raise click.ClickException(f"Not sent: {result.code or result.kind}.")


def _send_account_days(days: list[dict[str, Any]]) -> None:
    from openshard import __version__
    from openshard.sync.transport import HttpsPlatformTransport

    link = _sync_link()
    if link is None:
        raise click.ClickException(_NOT_CONNECTED)
    _check_sent(HttpsPlatformTransport(link, user_agent=f"openshard/{__version__}").send_account_usage({
        "contract": "openshard.account-usage", "contract_version": "1", "provider": "openai", "days": days[-400:],
    }), "usage")


@usage_group.command("limits")
@click.option("--send", is_flag=True, help="Send this reading to your organisation's Spend tab.")
@click.option("--auto", type=click.Choice(["on", "off"]), help="Read and send it by itself while Openshard's background service runs.")
def usage_limits(send: bool, auto: str | None) -> None:
    """How much of your ChatGPT account's five-hour limit is used, as Codex reports it.

    ChatGPT Work shares no usage, but it uses this limit, so your organisation can
    give a rough cost for a block of work. Nothing leaves this computer without
    --send or --auto on, and then only the plan's name, the percent and when the
    window ends.
    """
    from openshard.sync import account_limits

    if auto is not None:
        if auto == "on" and _sync_link() is None:
            raise click.ClickException(_NOT_CONNECTED)
        account_limits.set_auto(auto == "on")
        click.echo("On. Read every 10 minutes while Openshard's background service runs." if auto == "on" else "Off.")
        if not send:
            return
    try:
        limit = account_limits.read_five_hour_limit()
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    except account_limits.READ_ERRORS as exc:
        raise click.ClickException("Codex did not return readable limits.") from exc
    if limit is None:
        click.echo("No five-hour limit window is open, so there is nothing to show or send.")
        return
    click.echo(f"{limit['used_percent']}% of the five-hour limit used. The window ends {limit['ends_at']}.")
    if not send:
        click.echo("Not sent. Add --send to use it on the Spend tab.")
        return
    link = _sync_link()
    if link is None:
        raise click.ClickException(_NOT_CONNECTED)
    _check_sent(account_limits.send(link, limit), "limits")
    click.echo("Sent to your organisation.")


@usage_group.command("trailers")
@click.option("--since", default=None, metavar="COMMIT|TIME",
              help="Start of the window (default: every message no commit has claimed yet).")
@click.option("--transcript", type=click.Path(path_type=Path), default=None,
              help="The committing agent's transcript (default: found from $CLAUDE_CODE_SESSION_ID).")
@click.option("--session", "session_id", default=None, help="Claude Code session id (default: $CLAUDE_CODE_SESSION_ID).")
@click.option("--append-to", "msg_file", type=click.Path(path_type=Path, dir_okay=False), default=None,
              help="Add the trailers to this commit message file instead of printing them.")
@click.option("--no-record", is_flag=True, default=False, help="Print only; do not claim this usage for the next commit.")
@click.pass_context
def usage_trailers_cmd(ctx: click.Context, since: str | None, transcript: Path | None, session_id: str | None,
                       msg_file: Path | None, no_record: bool) -> None:
    """Openshard-Tokens-* commit trailers for the committing agent's usage no commit has claimed yet.

    Counts only the transcript of the agent running this (main thread or one
    subagent); each message is claimed by one commit only. When usage cannot be
    stated exactly, nothing is printed and the exit code is 1.
    """
    from openshard.adapters.commit_usage_trailers import (
        UsageUnavailable,
        append_trailers,
        trailer_summary,
        usage_trailers,
    )

    def deliver(lines: list[str]) -> None:
        if msg_file is not None:
            append_trailers(msg_file, lines)
            click.echo(f"Added usage trailers: {trailer_summary(lines)}", err=True)
        else:
            click.echo("\n".join(lines))

    try:
        usage_trailers(Path.cwd(), session_id=session_id, transcript=transcript, since=since,
                       record=not no_record, hints=(str(msg_file),) if msg_file else (), deliver=deliver)
    except UsageUnavailable as exc:
        click.echo(f"No usage trailers: {exc} Usage stays unknown.", err=True)
        ctx.exit(_EXIT_REFUSED)


@usage_group.group("reconcile")
def usage_reconcile_group() -> None:
    """Attach later usage to a receipt with the same runtime identity."""


def _finish(ctx: click.Context, result: Any, as_json: bool, *, product: str = "Cursor") -> None:
    from openshard.history.usage_evidence import OUTCOME_RECORDED, OUTCOME_UNCHANGED

    if as_json:
        click.echo(json.dumps(result.to_dict(), indent=2))
    elif result.outcome == OUTCOME_RECORDED:
        click.echo(f"Recorded {product} usage for Receipt {result.receipt_id}.")
    elif result.outcome == OUTCOME_UNCHANGED:
        click.echo(f"Already recorded for Receipt {result.receipt_id}; nothing new.")
    elif result.outcome == "pending":
        click.echo(f"Pending: {result.detail}. Nothing recorded; usage stays unknown. Try again later.")
    else:
        click.echo(f"Not recorded ({result.outcome}): {result.detail}. Usage stays unknown.")
    if result.outcome not in (OUTCOME_RECORDED, OUTCOME_UNCHANGED, "pending"):
        ctx.exit(_EXIT_REFUSED)


def _api_key(env_name: str) -> str:
    key = os.environ.get(env_name, "").strip()
    if not key:
        raise click.ClickException(f"set {env_name} (or pass --from-file with a saved API response)")
    return key


@usage_reconcile_group.command("codex")
@click.option("--receipt", "receipt_ref", default=None, metavar="ID", help="Default: latest Receipt.")
@click.option("--json", "as_json", is_flag=True, default=False)
@click.pass_context
def reconcile_codex(ctx: click.Context, receipt_ref: str | None, as_json: bool) -> None:
    """Read an estimate for one exact Codex hook thread. Never use account totals."""
    from openshard.adapters.codex_thread_usage import reconcile_thread

    root, entries = _history()
    picked = _select(entries, receipt_ref)
    if picked is None:
        raise click.ClickException("no matching Receipt in this repository's history")
    result = reconcile_thread(root, entries, picked[1])
    if not as_json and result.outcome in ("unavailable", "no_match", "ambiguous"):
        raise click.ClickException(result.detail)
    _finish(ctx, result, as_json, product="estimated Codex thread")


@usage_reconcile_group.command("codex-app-server")
@click.option("--from-file", "from_file", required=True, metavar="PATH",
              help="Saved thread/tokenUsage/updated JSON notification ('-' for stdin).")
@click.option("--receipt", "receipt_ref", default=None, metavar="ID",
              help="Refuse unless this Receipt carries the notification's exact Codex thread id.")
@click.option("--json", "as_json", is_flag=True, default=False)
@click.pass_context
def reconcile_codex_app_server(
    ctx: click.Context, from_file: str, receipt_ref: str | None, as_json: bool,
) -> None:
    """Attach exact Codex App Server thread token counters to the same Receipt.

    The notification's threadId must exactly equal the session id Openshard
    observed through Codex hooks. Regular ChatGPT chats are never inferred to
    be Codex threads. Dollars, when derivable, are dated list-rate estimates,
    not ChatGPT subscription charges or an invoice.
    """
    from openshard.adapters.openai_usage import reconcile_app_server_usage

    root, entries = _history()
    body = _read_json(from_file)
    result = reconcile_app_server_usage(root, entries, body, receipt_ref=receipt_ref)
    _finish(ctx, result, as_json, product="OpenAI Codex")


@usage_reconcile_group.command("cursor-agent")
@click.argument("agent_id")
@click.option("--run-id", default=None, metavar="RUN", help="Only this run of the agent (run-...).")
@click.option("--from-file", "from_file", default=None, metavar="PATH",
              help="A saved GET /v1/agents/{id}/usage response ('-' for stdin) instead of calling Cursor.")
@click.option("--receipt", "receipt_ref", default=None, metavar="ID",
              help="Refuse unless this Receipt is the one carrying AGENT_ID.")
@click.option("--json", "as_json", is_flag=True, default=False)
@click.pass_context
def reconcile_cursor_agent(
    ctx: click.Context, agent_id: str, run_id: str | None, from_file: str | None,
    receipt_ref: str | None, as_json: bool,
) -> None:
    """Cloud Agents API usage (tokens) for AGENT_ID (bc-...), onto the Receipt captured for it.

    Reads CURSOR_API_KEY. Cursor reports zeros for a run with no recorded
    usage yet; that is reported as pending and nothing is recorded.
    """
    from openshard.adapters.cursor_usage import (
        ENV_API_KEY,
        fetch_agent_usage,
        reconcile_agent_usage,
    )

    root, entries = _history()
    if from_file:
        body = _read_json(from_file)
    else:
        body, err = fetch_agent_usage(agent_id, _api_key(ENV_API_KEY), run_id=run_id)
        if body is None:
            raise click.ClickException(err)
    result = reconcile_agent_usage(root, entries, agent_id, body, run_id=run_id, receipt_ref=receipt_ref)
    _finish(ctx, result, as_json)


@usage_reconcile_group.command("cursor-events")
@click.option("--receipt", "receipt_ref", default=None, metavar="ID", help="receipt_id, shard_id or run_id (default: latest).")
@click.option("--from-file", "from_file", default=None, metavar="PATH",
              help="Saved POST /teams/filtered-usage-events response page(s) ('-' for stdin) instead of calling Cursor.")
@click.option("--json", "as_json", is_flag=True, default=False)
@click.pass_context
def reconcile_cursor_events(
    ctx: click.Context, receipt_ref: str | None, from_file: str | None, as_json: bool,
) -> None:
    """Admin API usage events (tokens, model, charged cost) carrying this Receipt's Cursor id.

    Reads CURSOR_ADMIN_API_KEY. Only events whose conversationId /
    cloudAgentId equal the id the capture observed are used, within an hour
    of the Receipt's capture window.
    """
    from openshard.adapters.cursor_usage import (
        ENV_ADMIN_API_KEY,
        EVENT_WINDOW_SLACK_MS,
        KEY_CLOUD_AGENT,
        fetch_usage_events,
        receipt_keys,
        receipt_window_ms,
        reconcile_usage_events,
    )

    root, entries = _history()
    picked = _select(entries, receipt_ref)
    if picked is None:
        raise click.ClickException("no matching Receipt in this repository's history")
    _, entry = picked
    body: object
    if from_file:
        body = _read_json(from_file)
    else:
        start, end = receipt_window_ms(entry)
        if start is None or end is None:
            raise click.ClickException("this Receipt has no capture window to query Cursor for")
        agent = receipt_keys(entry).get(KEY_CLOUD_AGENT, (None, None))[0]
        pages, err = fetch_usage_events(
            _api_key(ENV_ADMIN_API_KEY), start_ms=start - EVENT_WINDOW_SLACK_MS, end_ms=end + EVENT_WINDOW_SLACK_MS,
            cloud_agent_id=agent,
        )
        if pages is None:
            raise click.ClickException(err)
        body = pages
    result = reconcile_usage_events(root, entries, entry, body)
    _finish(ctx, result, as_json)


@usage_group.command("coverage")
@click.option("--from-file", type=str, help="Hosted JSON array or receipts object. Use - for stdin.")
@click.option("--limit", type=click.IntRange(1, 1000), default=50, show_default=True)
@click.option("--require", "required", type=click.Choice(["agent", "model", "effort", "tokens", "cost"]), multiple=True)
@click.option("--json", "as_json", is_flag=True)
def usage_coverage(from_file: str | None, limit: int, required: tuple[str, ...], as_json: bool) -> None:
    """Count available usage fields. Fail if any selected receipt lacks a required field."""
    from openshard.history.usage_coverage import coverage, local_rows
    from openshard.history.usage_evidence import load_usage_attestations

    if from_file:
        try:
            data = _read_json(from_file)
        except OSError as exc:
            raise click.ClickException("Cannot read receipt export") from exc
        rows = data.get("receipts") if isinstance(data, dict) else data
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise click.ClickException("Expected an array of receipts or a receipts object")
        rows = rows[:limit]
    else:
        root, entries = _history(limit)
        rows = local_rows(entries, load_usage_attestations(root / ".openshard"))
    if not rows:
        raise click.ClickException("No receipts to check")
    result = coverage(rows, required)
    if as_json:
        click.echo(json.dumps(result, indent=2))
    else:
        click.echo(f"{len(rows)} receipts. Counts show field availability only.")
        for agent, counts in result["by_agent"].items():
            values = " · ".join(f"{key} {counts[key]}/{counts['receipts']}" for key in result["fields"])
            click.echo(f"{agent}  {values}")
        if required:
            click.echo(f"Missing required fields on {result['missing_required']} receipts")
    if result["missing_required"]:
        raise click.exceptions.Exit(1)
