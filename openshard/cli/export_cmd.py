"""Write local history out as files: runs, interactions and failure memory."""

import json
from pathlib import Path

import click

from openshard.cli.run_entries import _LOG_PATH
from openshard.cli.run_entries import load_run_entries as _load_run_entries
from openshard.cli.run_output import _model_label, _profile_display_label
from openshard.history.run_cost import run_cost_usd


def _baseline_export_fields(
    prompt_tokens: int,
    completion_tokens: int,
    actual_cost: float | None,
) -> dict:
    from openshard.cost.baseline import compute_baseline_comparison
    cmp = compute_baseline_comparison(prompt_tokens, completion_tokens, actual_cost)
    if cmp is None:
        return {
            "frontier_baseline_cost_usd": None,
            "estimated_saving_usd": None,
            "estimated_saving_percent": None,
        }
    return {
        "frontier_baseline_cost_usd": cmp["frontier_baseline_cost_usd"],
        "estimated_saving_usd": cmp["estimated_saving_usd"],
        "estimated_saving_percent": cmp["estimated_saving_percent"],
    }


def _export_verification_block(receipt) -> dict:  # receipt: ShardReceipt | None
    """Compact, safe verification block for machine output.

    Uses the canonical verification signal from the receipt. Contains only
    bounded scalars and a safe summary reason, never raw command output.
    """
    from openshard.history.proof_signals import verification_status_from_receipt

    if receipt is None:
        return {
            "status": None,
            "reason": "",
            "returncode": None,
            "duration_seconds": None,
            "raw_output_stored": False,
        }
    return {
        "status": verification_status_from_receipt(receipt),
        "reason": getattr(receipt, "verification_reason", "") or "",
        "returncode": getattr(receipt, "verification_returncode", None),
        "duration_seconds": getattr(receipt, "verification_duration_seconds", None),
        "raw_output_stored": bool(getattr(receipt, "verification_raw_output_stored", False)),
    }


def _export_verification_truth(receipt) -> dict | None:  # receipt: ShardReceipt | None
    """The shared interpretation (history/verification_truth.py) for machine output."""
    if receipt is None:
        return None
    from openshard.history.verification_truth import interpret_receipt

    return interpret_receipt(receipt).to_dict()


def _routing_truth_export(entry: dict) -> dict:
    """Honest routing-truth block for JSON export. Recomputed so old records
    (written before routing_truth was persisted) also get it. Never raises."""
    try:
        from openshard.history.routing_truth import (
            build_routing_truth,
            routing_truth_to_dict,
        )
        return routing_truth_to_dict(build_routing_truth(entry))
    except Exception:
        return {}


def _export_run_entry(entry: dict, include_notes: bool = False, include_timeline: bool = False, receipt=None) -> dict:  # receipt: ShardReceipt | None
    from openshard.history.capture_completeness import (
        derive_capture_completeness as _derive_capture_completeness,
    )
    from openshard.history.receipt_identity import stored_receipt_id as _stored_receipt_id
    from openshard.history.task_identity import stored_task_id as _stored_task_id

    stage_runs = entry.get("stage_runs") or []
    is_ro = entry.get("routing_rationale") == "read-only analysis"

    def _stage_key(sr: dict) -> str | None:
        return sr.get("stage_type") or sr.get("stage")

    _ANALYSIS_STAGE_TYPES = {"analysis", "implementation", "execution", "work"}

    planning_model = next(
        (sr.get("model") for sr in stage_runs if _stage_key(sr) == "planning"), None
    )
    analysis_model = next(
        (sr.get("model") for sr in stage_runs if _stage_key(sr) in _ANALYSIS_STAGE_TYPES), None
    )

    feedback = entry.get("feedback") or {}
    tdr = entry.get("tier_dispatch_receipt") or {}

    row: dict = {
        "task":                      entry.get("task"),
        "timestamp":                 entry.get("timestamp"),
        "workflow":                  entry.get("workflow"),
        "execution_model":           entry.get("execution_model"),
        "planning_model":            planning_model,
        "analysis_model":            analysis_model,
        "routing_category":          entry.get("routing_category"),
        "routing_rationale":         entry.get("routing_rationale"),
        "routing_selected_model":    entry.get("routing_selected_model"),
        "routing_selected_provider": entry.get("routing_selected_provider"),
        "execution_profile":         entry.get("execution_profile"),
        "execution_mode_label":      _profile_display_label(entry.get("execution_profile"), is_readonly=is_ro),
        "verification_attempted":    entry.get("verification_attempted"),
        "verification_passed":       entry.get("verification_passed"),
        "verification":              _export_verification_block(receipt),
        "verification_truth":        _export_verification_truth(receipt),
        "duration_seconds":          entry.get("duration_seconds"),
        "total_cost_usd":            run_cost_usd(entry),
        "prompt_tokens":             entry.get("prompt_tokens"),
        "completion_tokens":         entry.get("completion_tokens"),
        "total_tokens":              entry.get("total_tokens"),
        "files_created":             entry.get("files_created"),
        "files_updated":             entry.get("files_updated"),
        "files_deleted":             entry.get("files_deleted"),
        "feedback_rating":           feedback.get("rating"),
        "feedback_note":             feedback.get("note"),
        "feedback_action":           feedback.get("action"),
        "correction_reason":         feedback.get("correction_reason"),
        "tier_dispatch_enabled":     tdr.get("enabled"),
        "tier_dispatch_applied":     tdr.get("applied"),
        "tier_dispatch_work_model":  tdr.get("executor_model"),
        "routing_truth":             _routing_truth_export(entry),
        "summary":                   entry.get("summary"),
        "import_source":             entry.get("import_source"),
        "import_method":             entry.get("import_method"),
        "executor":                  entry.get("executor"),
        # v0.4.4 additive fields: global identity, what the capture knows it
        # is missing, and per-file change provenance (None/[] for old records).
        "shard_id":                  entry.get("shard_id"),
        "receipt_id":                _stored_receipt_id(entry),
        "task_id":                   _stored_task_id(entry),
        "capture_completeness":      _derive_capture_completeness(entry),
        "changes":                   entry.get("changes") if isinstance(entry.get("changes"), dict) else None,
        "files_detail":              [f for f in (entry.get("files_detail") or []) if isinstance(f, dict)][:200],
        **_baseline_export_fields(
            entry.get("prompt_tokens") or 0,
            entry.get("completion_tokens") or 0,
            entry.get("estimated_cost"),
        ),
    }
    if include_notes:
        row["notes"] = entry.get("notes") or []
    if include_timeline:
        from openshard.history.timeline import project_timeline_for_export
        row["timeline"] = project_timeline_for_export(entry.get("run_timeline") or [])
    if receipt is not None:
        from dataclasses import asdict as _asdict
        row["provenance"] = [_asdict(p) for p in receipt.provenance]
        row["events"] = [_asdict(e) for e in receipt.events]
    else:
        row["provenance"] = []
        row["events"] = []
    return row


def _render_export_preview(rows: list[dict]) -> None:
    _TW, _MW, _MDW, _CW, _SW = 21, 10, 11, 10, 10
    click.echo("Export preview")
    click.echo(f"\nRuns: {len(rows)}\n")
    click.echo(
        "Time".ljust(_TW) + "Mode".ljust(_MW) + "Model".ljust(_MDW)
        + "Cost".ljust(_CW) + "Saving".ljust(_SW) + "Feedback"
    )
    for row in rows:
        ts = (row.get("timestamp") or "").rstrip("Z").replace("T", " ")[:16]
        mode = row.get("execution_mode_label") or "-"
        model_raw = row.get("execution_model") or ""
        model = _model_label(model_raw) if model_raw else "-"
        cost = row.get("total_cost_usd")
        cost_s = f"${cost:.4f}" if cost is not None else "-"
        pct = row.get("estimated_saving_percent")
        saving_s = f"{pct}%" if pct is not None else "-"
        feedback = row.get("feedback_rating") or "-"
        click.echo(
            ts.ljust(_TW) + mode.ljust(_MW) + model.ljust(_MDW)
            + cost_s.ljust(_CW) + saving_s.ljust(_SW) + feedback
        )


@click.command("export-runs")
@click.option("--output", default=None, help="Write JSONL to this path instead of stdout.")
@click.option("--limit", default=None, type=click.IntRange(min=1), help="Export most recent N entries.")
@click.option("--with-notes", is_flag=True, default=False, help="Include run notes in export.")
@click.option("--preview", is_flag=True, default=False, help="Print a human-readable table instead of JSONL.")
def export_runs(output: str | None, limit: int | None, with_notes: bool, preview: bool) -> None:
    """Export run history as clean JSONL for eval analysis and review."""
    if preview and output:
        raise click.UsageError("--preview and --output cannot be used together; preview is terminal-only.")
    log_path = Path.cwd() / _LOG_PATH
    if not log_path.exists():
        click.echo("No run history found. Run 'openshard setup', then use your coding agent.")
        return
    entries = _load_run_entries(log_path, limit)
    if not entries:
        click.echo("No runs recorded yet.")
        return
    rows = [_export_run_entry(e, include_notes=with_notes) for e in entries]
    if preview:
        _render_export_preview(rows)
        return
    lines = "\n".join(json.dumps(r) for r in rows)
    if output:
        output_path = Path(output)
        if output_path.parent != Path("."):
            output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(lines + "\n", encoding="utf-8")
    else:
        click.echo(lines)


@click.command("interactions")
@click.option(
    "--last",
    "last_n",
    default=10,
    type=click.IntRange(min=1),
    show_default=True,
    help="Show the most recent N interaction events.",
)
def interactions_cmd(last_n: int) -> None:
    """Show recent developer interaction events."""
    from openshard.history.interactions import load_interaction_events
    events = load_interaction_events()
    if not events:
        click.echo("No interaction events recorded yet.")
        return
    recent = events[-last_n:]
    _TW, _ETW, _SW = 20, 30, 8
    click.echo("Time".ljust(_TW) + "Event Type".ljust(_ETW) + "Accept".ljust(_SW) + "Summary")
    for evt in recent:
        ts = (evt.timestamp or "").rstrip("Z").replace("T", " ")[:16]
        etype = (evt.event_type or "-")[:_ETW - 1]
        accepted = (
            "yes" if evt.accepted is True
            else "no" if evt.accepted is False
            else "-"
        )
        summary = (evt.summary or "")[:60]
        click.echo(ts.ljust(_TW) + etype.ljust(_ETW) + accepted.ljust(_SW) + summary)


@click.command("export-interactions")
@click.option("--output", default=None, help="Write JSONL to this path instead of stdout.")
@click.option(
    "--redacted",
    is_flag=True,
    default=False,
    help="Replace summary with '[redacted]' and metadata with {}.",
)
def export_interactions(output: str | None, redacted: bool) -> None:
    """Export developer interaction events as JSONL."""
    from openshard.history.interactions import _event_to_dict, load_interaction_events
    events = load_interaction_events()
    if not events:
        click.echo("No interaction events recorded yet.")
        return
    rows: list[dict] = []
    for evt in events:
        d = _event_to_dict(evt)
        if redacted:
            d["summary"] = "[redacted]"
            d["correction_reason"] = None
            d["related_file_paths"] = []
            d["metadata"] = {}
        rows.append(d)
    lines = "\n".join(json.dumps(r) for r in rows)
    if output:
        output_path = Path(output)
        if output_path.parent != Path("."):
            output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(lines + "\n", encoding="utf-8")
    else:
        click.echo(lines)


@click.command("failure-memory")
@click.option(
    "--last",
    "last_n",
    default=10,
    type=click.IntRange(min=1),
    show_default=True,
    help="Show the most recent N failure memory events.",
)
def failure_memory_cmd(last_n: int) -> None:
    """Show recent native verification failure events."""
    from openshard.history.failure_memory import recent_failure_memory
    events = recent_failure_memory(limit=last_n)
    if not events:
        click.echo("No failure memory events recorded yet.")
        return
    _TW, _FTW, _MW = 20, 18, 8
    click.echo(
        "Time".ljust(_TW) + "Failure Type".ljust(_FTW)
        + "Exit".ljust(_MW) + "Retry".ljust(_MW) + "Task"
    )
    for evt in events:
        ts = (evt.timestamp or "").rstrip("Z").replace("T", " ")[:16]
        ftype = (evt.failure_type or "-")[:_FTW - 1]
        retry_s = "yes" if evt.retry_attempted else "no"
        task_s = (evt.task_summary or "")[:50]
        click.echo(
            ts.ljust(_TW) + ftype.ljust(_FTW)
            + str(evt.exit_code).ljust(_MW) + retry_s.ljust(_MW) + task_s
        )


@click.command("export-failure-memory")
@click.option("--output", default=None, help="Write JSONL to this path instead of stdout.")
@click.option(
    "--redacted",
    is_flag=True,
    default=False,
    help="Replace task_summary with '[redacted]' and model with 'redacted'.",
)
def export_failure_memory(output: str | None, redacted: bool) -> None:
    """Export native failure memory events as JSONL."""
    from openshard.history.failure_memory import _event_to_dict, load_failure_memory_events
    events = load_failure_memory_events()
    if not events:
        click.echo("No failure memory events recorded yet.")
        return
    rows: list[dict] = []
    for evt in events:
        d = _event_to_dict(evt)
        if redacted:
            d["task_summary"] = "[redacted]"
            d["model"] = "redacted"
        rows.append(d)
    lines = "\n".join(json.dumps(r) for r in rows)
    if output:
        output_path = Path(output)
        if output_path.parent != Path("."):
            output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(lines + "\n", encoding="utf-8")
    else:
        click.echo(lines)
