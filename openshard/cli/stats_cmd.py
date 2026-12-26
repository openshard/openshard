"""``openshard stats``: honest local counts over this repository's Receipts."""

from __future__ import annotations

import json

import click

from openshard.cli.run_entries import load_run_entries as _load_run_entries
from openshard.cli.run_entries import newest_numbered_records as _newest_runs
from openshard.cli.shared import _locate_history, _machine_envelope, _telemetry_command


@click.group("stats", invoke_without_command=True)
@click.option("--limit", default=None, type=click.IntRange(min=1),
              help="Aggregate only the most recent N Shards (default: all).")
@click.option("--repo", "repo_filter", default=None,
              help="Only Shards recorded for this repository identity, remote URL, or folder name.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@click.pass_context
@_telemetry_command("stats")
def stats_group(ctx: click.Context, limit: int | None, repo_filter: str | None, as_json: bool) -> None:
    """Honest local counts over this repository's recorded Shards.

    Shards, agents, models (with an explicit unknown bucket), verification
    outcomes, estimated cost, provider-reported tokens, observed duration and
    most-changed files -- all derived from existing receipts, nothing scored
    or inferred. Subcommands give receipt-quality (completeness) and
    failure-category views.
    """
    if ctx.invoked_subcommand is not None:
        return
    from openshard.cli.visibility import no_history_lines, render_stats, stats_json_body
    from openshard.history.query import recent_shards
    from openshard.history.stats import compute_history_stats

    loc = _locate_history()
    page = recent_shards(limit=limit, repo=repo_filter, repo_path=loc.root)
    stats = compute_history_stats(
        page.items,
        total_attempts=page.total_attempts if limit is None else None,
    )

    if as_json:
        status = "ok" if page.items else "not_found"
        click.echo(json.dumps(
            _machine_envelope("stats", status, **stats_json_body(stats, loc, limited_to=limit)), indent=2,
        ))
        return
    if not page.items:
        if repo_filter and loc.runs_path.exists():
            click.echo(f"No Shards recorded for repository filter '{repo_filter}' in {loc.display_name}.")
            return
        for line in no_history_lines(loc):
            click.echo(line)
        return
    for line in render_stats(stats, loc, limited_to=limit):
        click.echo(line)


@stats_group.command("completeness")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
@click.option("--limit", default=20, type=click.IntRange(min=1),
              help="Evaluate only the most recent N receipts (default 20).")
def stats_completeness(as_json: bool, limit: int) -> None:
    """Score recent Shard receipts for completeness.

    Local, deterministic, receipt-based: reports a completeness heuristic plus
    the fields that are consistently present (strong) or missing (weak) across
    recent runs. No network, no model calls; no secrets or absolute paths leak.
    """
    from openshard.history.completeness import evaluate_completeness
    from openshard.history.shard_contract import build_shard_receipt

    recent = _newest_runs(_locate_history().runs_path, limit)

    if not recent:
        if as_json:
            payload = _machine_envelope(
                "stats completeness", "not_found",
                runs_checked=0,
                average_score_percent=0,
                field_presence={},
                strong_fields=[],
                weak_fields=[],
                recommendations=[],
                receipts=[],
            )
            click.echo(json.dumps(payload, indent=2))
        else:
            click.echo("No run history found. Run 'openshard run' to get started.")
        return

    receipts = [build_shard_receipt(entry, index=index) for index, entry in recent]
    report = evaluate_completeness(receipts)

    if as_json:
        payload = _machine_envelope(
            "stats completeness", "ok",
            runs_checked=report.runs_checked,
            average_score_percent=report.average_score_percent,
            field_presence=report.field_presence,
            strong_fields=report.strong_fields,
            weak_fields=report.weak_fields,
            recommendations=report.recommendations,
            receipts=[
                {
                    "shard_id": rc.shard_id,
                    "score_percent": rc.score_percent,
                    "present_fields": rc.present_fields,
                    "missing_fields": rc.missing_fields,
                }
                for rc in report.receipts
            ],
        )
        click.echo(json.dumps(payload, indent=2))
        return

    click.echo("\nShard receipt completeness")
    click.echo(f"  runs checked:         {report.runs_checked}")
    click.echo(f"  average completeness: {report.average_score_percent}%")

    if report.strong_fields:
        click.echo(f"\n  strong fields:  {', '.join(report.strong_fields)}")
    if report.weak_fields:
        weak_display = ", ".join(
            f"{name} ({report.field_presence[name]['presence_percent']}%)"
            for name in report.weak_fields
        )
        click.echo(f"  weak fields:    {weak_display}")

    if report.recommendations:
        click.echo("\n  recommendations:")
        for rec in report.recommendations:
            click.echo(f"    - {rec}")


@stats_group.command("routing")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
@click.option("--limit", default=None, type=click.IntRange(min=1),
              help="Use only the most recent N runs (default: all).")
def stats_routing(as_json: bool, limit: int | None) -> None:
    """Descriptive routing outcomes per (class, model) from recorded runs.

    Local and read-only: derives outcomes from existing receipts and reports
    verified-success rate, retries, escalations, cost and latency with
    explicit coverage counts. Not a ranking and not a learned router.
    """
    from openshard.routing.adaptive.report import build_routing_report

    entries = _load_run_entries(_locate_history().runs_path, limit)
    if not entries:
        if as_json:
            click.echo(json.dumps(_machine_envelope("stats routing", "not_found", runs=0, groups=[]), indent=2))
        else:
            click.echo("No run history found. Run 'openshard run' to get started.")
        return

    report = build_routing_report(entries)
    if as_json:
        click.echo(json.dumps(_machine_envelope("stats routing", "ok", **report), indent=2))
        return

    ov = report["overall"]
    click.echo("\nRouting outcomes (descriptive)")
    click.echo(f"  runs: {report['runs']}   verified known: {ov['verification_known']}"
               f"   shadow comparable: {ov['shadow_comparable']}")
    for g in report["groups"]:
        rate = g["verified_success_rate"]
        rate_s = "n/a" if rate is None else f"{rate:.0%} ({g['verified_successes']}/{g['verification_known']})"
        click.echo(f"  {g['routing_class']:<20}{g['model']:<44} runs={g['runs']:<4}"
                   f"verified={rate_s}  retries={g['retries_observed']}  escalations={g['escalations']}")
    for note in report["notes"]:
        click.echo(f"  note: {note}")


@stats_group.command("failures")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Machine-readable output (valid JSON only).")
@click.option("--limit", default=20, type=click.IntRange(min=1),
              help="Classify only the most recent N receipts (default 20).")
def stats_failures(as_json: bool, limit: int) -> None:
    """Classify recent runs into stable failure categories.

    Local, deterministic, receipt-based: reads existing Shard/run metadata and
    classifies each recent run into one failure category (or no failure). No
    network, no model calls; no secrets, raw error messages, or absolute paths
    leak.
    """
    from openshard.history.failures import evaluate_failures
    from openshard.history.shard_contract import build_shard_receipt

    recent = _newest_runs(_locate_history().runs_path, limit)

    if not recent:
        if as_json:
            payload = _machine_envelope(
                "stats failures", "not_found",
                runs_checked=0,
                category_counts={},
                top_categories=[],
                recommendations=[],
                failures=[],
            )
            click.echo(json.dumps(payload, indent=2))
        else:
            click.echo("No run history found. Run 'openshard run' to get started.")
        return

    pairs = [(entry, build_shard_receipt(entry, index=index)) for index, entry in recent]
    report = evaluate_failures(pairs)

    if as_json:
        payload = _machine_envelope(
            "stats failures", "ok",
            runs_checked=report.runs_checked,
            category_counts=report.category_counts,
            top_categories=report.top_categories,
            recommendations=report.recommendations,
            failures=[
                {
                    "shard_id": fc.shard_id,
                    "category": fc.category,
                    "confidence": fc.confidence,
                    "reasons": fc.reasons,
                    "signals": fc.signals,
                }
                for fc in report.failures
            ],
        )
        click.echo(json.dumps(payload, indent=2))
        return

    failure_total = sum(
        count for name, count in report.category_counts.items()
        if name != "no_failure_detected"
    )

    click.echo("\nFailure taxonomy")
    click.echo(f"  runs checked: {report.runs_checked}")
    click.echo(f"  failures:     {failure_total}")

    if report.top_categories:
        click.echo("\n  top failure categories:")
        for tc in report.top_categories:
            click.echo(f"    {tc['category']:<22}{tc['count']}")

    if report.recommendations:
        click.echo("\n  recommendations:")
        for rec in report.recommendations:
            click.echo(f"    - {rec}")

    if report.failures:
        click.echo("\n  recent failures:")
        for fc in report.failures:
            click.echo(f"    {fc.shard_id:<12}{fc.category} ({fc.confidence})")
