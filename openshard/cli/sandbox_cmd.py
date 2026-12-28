"""Look at, apply and undo what a sandboxed run changed: ``apply-last``, ``diff-last`` and their neighbours."""

from pathlib import Path

import click

from openshard.cli.run_entries import load_latest_run as _load_latest_run
from openshard.history.sandbox_apply_receipts import (
    SandboxApplyReceipt,
    log_sandbox_apply_receipt,
    recent_sandbox_apply_receipts,
)
from openshard.run.pipeline import _LOG_PATH


@click.command("apply-last")
@click.option("--dry-run", is_flag=True, default=False, help="Show what would be applied without copying files.")
@click.option("--file", "include_files", multiple=True, help="Only apply this relative file path. Can be used multiple times.")
@click.option("--exclude", "exclude_files", multiple=True, help="Exclude this relative file path. Can be used multiple times.")
@click.option("--candidate", "candidate_index", default=None, type=click.IntRange(min=1),
              help="Apply files from a specific candidate (1-based index).")
@click.option("--yes", "assume_yes", is_flag=True, default=False,
              help="Approve policy 'ask' paths (e.g. CI/config files) without prompting.")
def apply_last(dry_run: bool, include_files: tuple[str, ...], exclude_files: tuple[str, ...], candidate_index: int | None, assume_yes: bool) -> None:
    """Promote files from the most recent sandbox run into the real repo."""
    from openshard.native.sandbox_apply import (
        apply_sandbox_changes,
        extract_candidate_sandbox_path_from_entry,
        extract_sandbox_path_from_entry,
        filter_sandbox_changed_files,
        list_sandbox_changed_files,
    )

    log_path = Path.cwd() / _LOG_PATH
    latest = _load_latest_run(log_path)
    if latest is None:
        click.echo("No run history found. Run a task first with 'openshard run'.")
        return

    _, entry = latest

    if entry.get("executor") != "native":
        click.echo("Latest run is not a native run.")
        return

    if candidate_index is not None:
        sandbox_path_str = extract_candidate_sandbox_path_from_entry(entry, candidate_index)
        if not sandbox_path_str:
            click.echo(f"Candidate {candidate_index} has no sandbox path to apply.")
            return
    else:
        sandbox_path_str = extract_sandbox_path_from_entry(entry)
        if not sandbox_path_str:
            click.echo("Latest native run has no sandbox path to apply.")
            return

    include = list(include_files) or None
    exclude = list(exclude_files) or None

    sandbox_path = Path(sandbox_path_str)
    all_files = list_sandbox_changed_files(Path.cwd(), sandbox_path)
    files = filter_sandbox_changed_files(all_files, include=include, exclude=exclude)

    if not files:
        if include or exclude:
            click.echo("No sandbox changes matched the apply selection.")
        else:
            click.echo("No sandbox changes to apply.")
        log_sandbox_apply_receipt(SandboxApplyReceipt(
            source_run_id=entry.get("timestamp", ""),
            sandbox_path=str(sandbox_path),
            applied=False,
            files_applied=[],
            files_skipped=[],
            dry_run=False,
            reason="No sandbox changes to apply.",
        ))
        return

    click.echo(f"Sandbox: {sandbox_path_str}")
    click.echo("")
    if dry_run:
        click.echo(f"Would apply {len(files)} file(s):")
        for f in files:
            click.echo(f"  - {f}")
        log_sandbox_apply_receipt(SandboxApplyReceipt(
            source_run_id=entry.get("timestamp", ""),
            sandbox_path=str(sandbox_path),
            applied=False,
            files_applied=[],
            files_skipped=[],
            dry_run=True,
            reason="dry run",
        ))
        return

    click.echo(f"Files to apply ({len(files)}):")
    for f in files:
        click.echo(f"  - {f}")
    click.echo("")

    def _approver(rel: str, _decision) -> tuple[bool, str]:
        if assume_yes:
            return True, "flag_yes"
        try:
            granted = click.confirm(f"Policy requires approval to write {rel}. Apply?", default=False)
        except click.Abort:
            granted = False
        return granted, "interactive_prompt"

    result = apply_sandbox_changes(
        Path.cwd(), sandbox_path, include=include, exclude=exclude, approver=_approver,
    )

    log_sandbox_apply_receipt(SandboxApplyReceipt(
        source_run_id=entry.get("timestamp", ""),
        sandbox_path=str(sandbox_path),
        applied=result.applied,
        files_applied=list(result.files_applied),
        files_skipped=list(result.files_skipped),
        dry_run=False,
        reason=result.reason,
        policy=dict(result.policy_summary),
    ))

    if result.files_denied and not result.files_applied:
        raise click.ClickException("Blocked by policy: " + ", ".join(result.files_denied))
    if result.reason and not result.files_applied:
        raise click.ClickException(result.reason)

    click.echo(f"Applied {len(result.files_applied)} file(s) from sandbox.")
    for f in result.files_applied:
        click.echo(f"  - {f}")
    if result.files_skipped:
        click.echo(f"Skipped {len(result.files_skipped)} file(s).")
        for f in result.files_skipped:
            click.echo(f"  [skipped] {f}")


@click.command("candidates-last")
def candidates_last() -> None:
    """Show the candidate table for the most recent native run."""
    from openshard.native.sandbox_apply import get_candidate_records_from_entry

    log_path = Path.cwd() / _LOG_PATH
    latest = _load_latest_run(log_path)
    if latest is None:
        click.echo("No run history found.")
        return

    _, entry = latest
    if entry.get("executor") != "native":
        click.echo("Latest run is not a native run.")
        return

    records = get_candidate_records_from_entry(entry)
    if not records:
        click.echo("No candidate summary available.")
        return

    click.echo(f"{'Candidate':<10} {'Status':<10} {'Selected':<10} {'Score':<8} {'Files':<7} Exit")
    for r in records:
        idx = r.get("candidate_index", "?")
        status = r.get("verification_status", "")
        selected = "yes" if r.get("selected") else "no"
        score = r.get("score", 0.0)
        score_s = f"{score:.1f}"
        files = len(r.get("files_written") or [])
        ec = r.get("exit_code")
        exit_s = str(ec) if ec is not None else "-"
        click.echo(f"{idx:<10} {status:<10} {selected:<10} {score_s:<8} {files:<7} {exit_s}")


@click.command("diff-last")
@click.option("--full", "show_full", is_flag=True, default=False,
              help="Show full sandbox diff, not just stat summary.")
@click.option("--candidate", "candidate_index", default=None, type=click.IntRange(min=1),
              help="Show diff for a specific candidate (1-based index).")
def diff_last(show_full: bool, candidate_index: int | None) -> None:
    """Preview the diff from the most recent native sandbox run."""
    from openshard.native.sandbox_apply import (
        extract_candidate_sandbox_path_from_entry,
        extract_sandbox_path_from_entry,
    )
    from openshard.native.sandbox_diff import get_sandbox_diff

    log_path = Path.cwd() / _LOG_PATH
    if not log_path.exists():
        click.echo("No run history found.")
        return

    latest = _load_latest_run(log_path)
    if latest is None:
        click.echo("No runs recorded yet.")
        return

    _, entry = latest

    if entry.get("executor") != "native":
        click.echo("Latest run is not a native run.")
        return

    if candidate_index is not None:
        sandbox_path_str = extract_candidate_sandbox_path_from_entry(entry, candidate_index)
        if not sandbox_path_str:
            click.echo(f"Candidate {candidate_index} has no sandbox path to diff.")
            return
    else:
        sandbox_path_str = extract_sandbox_path_from_entry(entry)
        if not sandbox_path_str:
            click.echo("Latest native run has no sandbox path to diff.")
            return

    result = get_sandbox_diff(Path(sandbox_path_str), full=show_full)

    if not result.available:
        click.echo(f"No sandbox diff available: {result.reason}")
        return

    click.echo(f"Sandbox: {sandbox_path_str}")
    click.echo(f"Changed files ({len(result.files_changed)}):")
    for f in result.files_changed:
        click.echo(f"  - {f}")

    if result.stat_text:
        click.echo("")
        click.echo("Diff stat:")
        click.echo(result.stat_text)

    if show_full and result.diff_text:
        click.echo("")
        click.echo("Diff:")
        click.echo(result.diff_text)


@click.command("apply-receipts")
@click.option("--last", "last_n", default=10, type=click.IntRange(min=1), show_default=True)
def apply_receipts_cmd(last_n: int) -> None:
    """Show recent sandbox apply receipts."""
    receipts = recent_sandbox_apply_receipts(limit=last_n)
    if not receipts:
        click.echo("No sandbox apply receipts recorded yet.")
        return

    header = f"{'Time':<18} {'Applied':<8} {'Skipped':<8} {'Dry Run':<8} Sandbox"
    click.echo(header)
    for r in receipts:
        ts = r.timestamp[:16].replace("T", " ")
        dry = "yes" if r.dry_run else "no"
        click.echo(f"{ts:<18} {r.applied_count:<8} {r.skipped_count:<8} {dry:<8} {r.sandbox_path}")


@click.command("checkpoints")
@click.option("--last", "last_n", default=10, type=click.IntRange(min=1), show_default=True)
def checkpoints_cmd(last_n: int) -> None:
    """Show recent native run checkpoints."""
    from openshard.history.run_checkpoints import recent_run_checkpoints
    events = recent_run_checkpoints(limit=last_n)
    if not events:
        click.echo("No run checkpoints recorded yet.")
        return
    header = f"{'Time':<18} {'Run':<22} {'Stage':<14} {'Status':<10} {'Verify':<10} Retry"
    click.echo(header)
    for evt in events:
        ts = evt.timestamp[:16].replace("T", " ")
        run_short = evt.run_id[:20] if evt.run_id else "-"
        retry_s = "yes" if evt.retry_used else "no"
        verify_s = evt.verification_status or "-"
        click.echo(f"{ts:<18} {run_short:<22} {evt.stage:<14} {evt.status:<10} {verify_s:<10} {retry_s}")


@click.command("resume-last")
def resume_last() -> None:
    """Show safe resume guidance for the most recent native run (v0)."""
    from openshard.history.run_checkpoints import run_checkpoints_for_run
    from openshard.native.sandbox_apply import extract_sandbox_path_from_entry

    log_path = Path.cwd() / _LOG_PATH
    newest = _load_latest_run(log_path)
    if newest is None:
        click.echo("No run history found.")
        return

    _, entry = newest
    if entry.get("executor") != "native":
        click.echo("Latest run is not a native run.")
        return

    run_id = entry.get("timestamp", "")
    checkpoints = run_checkpoints_for_run(run_id)
    if not checkpoints:
        click.echo("No checkpoints found for latest native run.")
        return

    latest = checkpoints[-1]
    click.echo(f"Latest checkpoint: {latest.stage} ({latest.status})")

    sandbox_path_str = extract_sandbox_path_from_entry(entry)
    if sandbox_path_str and Path(sandbox_path_str).exists():
        click.echo("\nResume options:")
        click.echo("  openshard diff-last --full")
        click.echo("  openshard apply-last --dry-run")
        click.echo("  openshard apply-last")
    else:
        click.echo("\nNo live sandbox found. This run can be inspected, but not resumed from workspace.")
