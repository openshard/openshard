"""What a person said about a run: ``openshard feedback``, ``memory``, ``note`` and ``feedback-stats``."""

import datetime
from pathlib import Path

import click

from openshard.cli.run_entries import _LOG_PATH
from openshard.cli.run_entries import load_run_entries as _load_run_entries
from openshard.cli.run_output import _model_label
from openshard.cli.shared import _locate_history


def _record_feedback(
    outcome: str,
    reason: str | None,
    edited: bool,
    manual_fix_required: bool,
    ci_passed: bool,
    ci_failed: bool,
    pr_created: bool,
    pr_merged: bool,
) -> None:
    from openshard.history.store import SealedReceiptError, amend_latest_record

    loc = _locate_history()
    log_path = loc.runs_path
    df: dict = {
        "schema_version": 1,
        "outcome": outcome,
        "reason": reason or None,
        "edited": edited,
        "manual_fix_required": manual_fix_required,
        "ci_passed": ci_passed,
        "ci_failed": ci_failed,
        "pr_created": pr_created,
        "pr_merged": pr_merged,
        "recorded_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "source": "cli",
    }

    def _attach(record: dict) -> None:
        existing = record.get("developer_feedback")
        if outcome == "noted" and isinstance(existing, dict) and existing.get("outcome") not in (None, "noted"):
            # A note adds to the accept/reject/retry already given; it is not a new verdict.
            record["developer_feedback"] = {**existing, "note": df["reason"]}
            return
        record["developer_feedback"] = df

    try:
        amended = amend_latest_record(log_path, "developer_feedback", _attach)
    except SealedReceiptError as exc:
        raise click.ClickException(f"{exc}; sealed (imported) receipts are never amended.") from None
    if amended is None:
        raise click.ClickException("No run history found. Run 'openshard setup', then use your coding agent.")
    try:
        from openshard.history.interactions import DeveloperInteractionEvent, log_interaction_event
        _event_type_map = {
            "accepted": "feedback_accepted",
            "rejected": "feedback_rejected",
            "needs-retry": "feedback_retried",
            "noted": "feedback_noted",
        }
        _accepted_map: dict[str, bool] = {
            "accepted": True,
            "rejected": False,
            "needs-retry": False,
        }
        _run_id = amended.get("timestamp") or ""
        _evt = DeveloperInteractionEvent(
            run_id=_run_id,
            event_type=_event_type_map.get(outcome, "feedback_noted"),
            summary=f"feedback outcome={outcome}",
            correction_reason=reason,
            accepted=_accepted_map.get(outcome),
            metadata={"edited": edited, "ci_passed": ci_passed, "ci_failed": ci_failed},
        )
        log_interaction_event(_evt, cwd=loc.root)
    except Exception:
        pass
    try:
        from openshard.history.memory import build_memory_entry, log_memory_entry
        _mem = build_memory_entry(amended, outcome, reason)
        log_memory_entry(_mem, cwd=loc.root)
    except Exception:
        pass


@click.group("feedback")
def feedback_group() -> None:
    """Record developer feedback for the most recent run."""


@feedback_group.command("accept")
@click.option("--edited", is_flag=True, default=False, help="You edited the output manually.")
@click.option("--ci-passed", is_flag=True, default=False, help="CI passed after this run.")
@click.option("--ci-failed", is_flag=True, default=False, help="CI failed after this run.")
@click.option("--pr-created", is_flag=True, default=False, help="A PR was created from this run.")
@click.option("--pr-merged", is_flag=True, default=False, help="The PR was merged.")
def feedback_accept(
    edited: bool,
    ci_passed: bool,
    ci_failed: bool,
    pr_created: bool,
    pr_merged: bool,
) -> None:
    """Mark the most recent run as accepted."""
    _record_feedback(
        outcome="accepted",
        reason=None,
        edited=edited,
        manual_fix_required=False,
        ci_passed=ci_passed,
        ci_failed=ci_failed,
        pr_created=pr_created,
        pr_merged=pr_merged,
    )
    click.echo("Feedback recorded: accepted")


@feedback_group.command("reject")
@click.option("--reason", default=None, help="Why the run was rejected.")
@click.option("--edited", is_flag=True, default=False, help="You edited the output manually.")
@click.option("--manual-fix-required", is_flag=True, default=False, help="A manual fix was required.")
@click.option("--ci-failed", is_flag=True, default=False, help="CI failed after this run.")
def feedback_reject(
    reason: str | None,
    edited: bool,
    manual_fix_required: bool,
    ci_failed: bool,
) -> None:
    """Mark the most recent run as rejected."""
    if not reason:
        click.echo("Tip: add --reason to help improve future routing.")
    _record_feedback(
        outcome="rejected",
        reason=reason,
        edited=edited,
        manual_fix_required=manual_fix_required,
        ci_passed=False,
        ci_failed=ci_failed,
        pr_created=False,
        pr_merged=False,
    )
    click.echo("Feedback recorded: rejected")


@feedback_group.command("retry")
@click.option("--reason", default=None, help="Why a retry was needed.")
@click.option("--manual-fix-required", is_flag=True, default=False, help="A manual fix was required.")
@click.option("--ci-failed", is_flag=True, default=False, help="CI failed after this run.")
def feedback_retry(
    reason: str | None,
    manual_fix_required: bool,
    ci_failed: bool,
) -> None:
    """Mark the most recent run as needing a retry."""
    if not reason:
        click.echo("Tip: add --reason to help improve future routing.")
    _record_feedback(
        outcome="needs-retry",
        reason=reason,
        edited=False,
        manual_fix_required=manual_fix_required,
        ci_passed=False,
        ci_failed=ci_failed,
        pr_created=False,
        pr_merged=False,
    )
    click.echo("Feedback recorded: needs-retry")


@feedback_group.command("note")
@click.argument("text")
def feedback_note(text: str) -> None:
    """Add a free-text note to the most recent run."""
    _record_feedback(
        outcome="noted",
        reason=text,
        edited=False,
        manual_fix_required=False,
        ci_passed=False,
        ci_failed=False,
        pr_created=False,
        pr_merged=False,
    )
    click.echo("Note recorded.")


@click.group("memory", invoke_without_command=True)
@click.pass_context
def memory_group(ctx: click.Context) -> None:
    """Browse what OpenShard has learned from your feedback."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@memory_group.command("list")
@click.option("--last", "last_n", default=10, show_default=True, type=int, help="Number of entries to show.")
def memory_list(last_n: int) -> None:
    """Show the most recent memory entries."""
    from openshard.history.memory import load_memory_entries

    entries = load_memory_entries()
    if not entries:
        click.echo("No memory entries yet. Give feedback after runs to start building memory.")
        return
    for entry in entries[-last_n:][::-1]:
        click.echo(f"{entry.recorded_at}  {entry.outcome:<12}  {entry.task_short}")


@memory_group.command("stats")
def memory_stats() -> None:
    """Show counts of memory entries by outcome."""
    from collections import Counter

    from openshard.history.memory import load_memory_entries

    entries = load_memory_entries()
    if not entries:
        click.echo("No memory entries yet.")
        return
    counts: Counter[str] = Counter(e.outcome for e in entries)
    click.echo(f"Total entries: {len(entries)}")
    click.echo(f"Accepted:      {counts.get('accepted', 0)}")
    click.echo(f"Rejected:      {counts.get('rejected', 0)}")
    click.echo(f"Needs-retry:   {counts.get('needs-retry', 0)}")
    rejected_reasons = [e.reason for e in entries if e.outcome == "rejected" and e.reason]
    if rejected_reasons:
        most_common_reason = Counter(rejected_reasons).most_common(1)[0][0]
        click.echo(f"Top rejection reason: {most_common_reason}")


@click.command("note")
@click.argument("text")
def note_cmd(text: str) -> None:
    """Attach a note to the most recent run."""
    from openshard.history.store import SealedReceiptError, amend_latest_record
    from openshard.security.secret_scan import scrub_text_for_secrets

    log_path = _locate_history().runs_path
    scrubbed, _ = scrub_text_for_secrets(text[:500], source_label="<note>")
    note_item = {
        "text": scrubbed,
        "recorded_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "schema_version": 1,
    }

    def _attach(record: dict) -> None:
        existing = record.get("notes")
        if isinstance(existing, list) and all(isinstance(n, dict) for n in existing):
            existing.append(note_item)
            record["notes"] = existing
        else:
            record["notes"] = [note_item]

    try:
        amended = amend_latest_record(log_path, "note", _attach)
    except SealedReceiptError as exc:
        raise click.ClickException(f"{exc}; sealed (imported) receipts are never amended.") from None
    if amended is None:
        click.echo("No run history found.")
        raise SystemExit(1)
    click.echo("Note recorded.")


@click.command("feedback-stats")
def feedback_stats() -> None:
    """Show local developer feedback stats."""
    log_path = Path.cwd() / _LOG_PATH
    entries = _load_run_entries(log_path)

    if not log_path.exists():
        click.echo("No run history found. Run 'openshard setup', then use your coding agent.")
        return

    if not entries:
        click.echo("No runs recorded yet.")
        return

    total = len(entries)
    feedback_entries = [e for e in entries if isinstance(e.get("feedback"), dict)]
    feedback_count = len(feedback_entries)

    if feedback_count == 0:
        click.echo("Developer feedback\n")
        click.echo(f"Runs: {total}")
        click.echo("Feedback: 0 recorded")
        click.echo("\nTip: add feedback with 'openshard feedback accept'")
        return

    counts = {"good": 0, "mixed": 0, "bad": 0}
    by_model: dict[str, dict[str, int]] = {}
    action_counts: dict[str, int] = {
        "accepted": 0, "rejected": 0, "edited": 0,
        "retried": 0, "partially-accepted": 0, "unknown": 0,
    }
    reason_counts: dict[str, int] = {}
    by_category: dict[str, dict[str, int]] = {}
    for entry in feedback_entries:
        fb = entry["feedback"]
        rating = fb.get("rating", "")
        if rating in counts:
            counts[rating] += 1
        raw_model = entry.get("execution_model") or entry.get("model") or "unknown"
        label = _model_label(raw_model)
        bucket = by_model.setdefault(label, {"good": 0, "mixed": 0, "bad": 0})
        if rating in bucket:
            bucket[rating] += 1
        action = fb.get("action")
        if action in action_counts:
            action_counts[action] += 1
        reason = fb.get("correction_reason")
        if reason:
            reason_counts[reason] = reason_counts.get(reason, 0) + 1
        category = entry.get("routing_category")
        if category:
            cat_bucket = by_category.setdefault(category, {"good": 0, "mixed": 0, "bad": 0})
            if rating in cat_bucket:
                cat_bucket[rating] += 1

    percent = round(feedback_count / total * 100)

    click.echo("Developer feedback\n")
    click.echo(f"Runs: {total}")
    click.echo(f"Feedback: {feedback_count} recorded ({percent}%)")
    click.echo(f"Good:  {counts['good']}")
    click.echo(f"Mixed: {counts['mixed']}")
    click.echo(f"Bad:   {counts['bad']}")

    click.echo("\nBy model")
    for lbl, bucket in by_model.items():
        click.echo(f"  {lbl}: good={bucket['good']} mixed={bucket['mixed']} bad={bucket['bad']}")

    shown_actions = [(a, c) for a, c in action_counts.items() if c > 0]
    if shown_actions:
        click.echo("\nBy action")
        for action, count in shown_actions:
            click.echo(f"  {action}: {count}")

    if reason_counts:
        click.echo("\nCorrection reasons")
        for reason, count in sorted(reason_counts.items(), key=lambda x: -x[1]):
            click.echo(f"  {reason}: {count}")

    if by_category:
        click.echo("\nBy category")
        for cat, cat_bucket in by_category.items():
            click.echo(f"  {cat}: good={cat_bucket['good']} mixed={cat_bucket['mixed']} bad={cat_bucket['bad']}")

    notes = [
        (e["feedback"].get("rating", ""), e["feedback"].get("note", ""))
        for e in reversed(feedback_entries)
        if e["feedback"].get("note", "").strip()
    ][:5]

    if notes:
        click.echo("\nRecent notes")
        for rating, note in notes:
            click.echo(f"  {rating} — {note}")
