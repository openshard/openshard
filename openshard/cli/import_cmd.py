"""``openshard import``: Receipts for runs OpenShard did not control.

``import claude`` records a Claude Code session from a task description and
the repository's git state; ``import claude-transcript`` reconstructs one from
a Claude Code transcript whose hook events were lost. Neither invents
verification, cost or approval, and both mark their Receipts as imported.
"""
from __future__ import annotations

import json
from pathlib import Path

import click


@click.group("import")
def import_group() -> None:
    """Import an external AI coding session as an OpenShard receipt."""


@import_group.command("claude")
@click.option("--task", required=True, help="Task description given to Claude Code.")
@click.option("--model", default=None, help="Model used (e.g. claude-sonnet-4-6). Default: unknown.")
@click.option(
    "--notes", "notes_file", default=None, type=click.Path(),
    help="Optional notes/summary file. First 300 chars stored (scrubbed); raw content not kept.",
)
@click.option(
    "--repo-path", "repo_path", default=None, type=click.Path(),
    help="Repository path (default: current directory).",
)
@click.option("--dry-run", is_flag=True, default=False, help="Print the Shard without writing it.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
@click.option(
    "--shard",
    "shard_id",
    default=None,
    help=(
        "Attach this import as another attempt on an existing Shard. Must "
        "reference a Shard ID from a previous run."
    ),
)
@click.option(
    "--task-id",
    "task_id",
    default=None,
    help=(
        "Attach this import's receipt to an explicitly declared engineering "
        "task. Must be a task id from 'openshard task new'."
    ),
)
@click.option(
    "--base",
    "base_ref",
    default=None,
    help=(
        "Commit the session started from. Files committed since it are "
        "included; without it only uncommitted and new files are."
    ),
)
def import_claude(
    task: str,
    model: str | None,
    notes_file: str | None,
    repo_path: str | None,
    dry_run: bool,
    as_json: bool,
    shard_id: str | None,
    task_id: str | None,
    base_ref: str | None,
) -> None:
    """Import a Claude Code session as an OpenShard receipt.

    Creates a Shard from the task description and current git state.
    OpenShard did not control this run: verification, cost, and model
    details are not recorded unless explicitly provided.
    """
    from openshard.adapters.claude_code_import import (
        build_claude_code_import_entry,
        write_import_entry,
    )
    from openshard.history.run_attempt import UnknownShardError, resolve_shard_for_attempt
    from openshard.history.store import history_holding
    from openshard.history.task_identity import is_task_id

    cwd = Path(repo_path) if repo_path else Path.cwd()
    notes_path = Path(notes_file) if notes_file else None

    if notes_path is not None and not notes_path.is_file():
        raise click.BadParameter(
            f"Notes file not found: {notes_file}",
            param_hint="--notes",
        )
    if task_id is not None and not is_task_id(task_id):
        raise click.UsageError(
            f"--task-id {task_id!r} is not a well-formed task id "
            "(expected 'task_' + UUIDv7 from 'openshard task new')."
        )

    if base_ref is not None:
        base_ref = _resolve_commit(cwd, base_ref)

    attempt_number = 1
    if shard_id:
        try:
            shard_id, attempt_number = resolve_shard_for_attempt(
                shard_id, history_holding(cwd / ".openshard" / "runs.jsonl", shard_id), "", None,
            )
        except UnknownShardError as exc:
            raise click.UsageError(str(exc))

    runs_path = cwd / ".openshard" / "runs.jsonl"
    try:
        run_index = sum(1 for _ in runs_path.open(encoding="utf-8")) if runs_path.exists() else 0
    except Exception:
        run_index = None

    entry = build_claude_code_import_entry(
        task,
        model=model,
        notes_file=notes_path,
        repo_path=cwd,
        shard_id=shard_id,
        attempt_number=attempt_number,
        run_index=run_index,
        task_id=task_id,
        base_ref=base_ref,
    )

    if dry_run or as_json:
        click.echo(json.dumps(entry, indent=2))
        if dry_run:
            return

    if not dry_run:
        write_import_entry(entry, cwd)

    if not as_json:
        click.echo(f"Imported Claude Code receipt. Shard: {entry.get('shard_id')}")
        click.echo("OpenShard did not control this run.")
        from openshard.adapters.temporary_machine import echo_warning

        echo_warning(click.echo)
        if entry.get("files_source") == "not_available":
            click.echo("Git changes could not be read. The changed file count is unknown.")
        elif base_ref is None and not entry.get("files_detail"):
            click.echo(
                "No uncommitted or new files found. If the session already committed "
                "its work, re-run with --base <commit it started from> to include it."
            )


def _resolve_commit(repo: Path, ref: str) -> str:
    """The full hash of *ref* in *repo*, or a usage error (nothing is written)."""
    import subprocess

    from openshard.util.git import NO_WINDOW_KW

    try:
        result = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"],
            cwd=repo, capture_output=True, text=True, timeout=5.0, **NO_WINDOW_KW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise click.UsageError(f"Could not read git in {repo}: {exc}")
    if result.returncode != 0 or not result.stdout.strip():
        raise click.BadParameter(f"{ref!r} is not a commit in this repository.", param_hint="--base")
    return result.stdout.strip()


@import_group.command("claude-transcript")
@click.argument("transcript", type=click.Path(exists=True, dir_okay=False))
@click.option(
    "--repo", "repo_path", default=None, type=click.Path(file_okay=False),
    help="Repository the session worked in (default: current directory).",
)
@click.option("--write", is_flag=True, default=False, help="Write the reconstructed Receipt; the default is a dry run.")
@click.option(
    "--ended", is_flag=True, default=False,
    help="Treat the session as finished (end not observed) even if it was active in the last 30 minutes.",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
def import_claude_transcript(transcript: str, repo_path: str | None, write: bool, ended: bool, as_json: bool) -> None:
    """Reconstruct a Receipt from a Claude Code transcript whose hook events were lost.

    Everything in the result is labelled as reconstructed: tool calls, prompts
    and token usage (subagents included) are the transcript's; cost is an
    estimate at official list rates, unknown when a model has none; git state
    and verification were not observed. A session idle for 30 minutes, or
    imported with --ended, is closed (its end was not observed) so it syncs.
    Nothing is written without --write, and nothing is ever written over a
    session that already has a Receipt here.
    """
    from openshard.adapters.claude_transcript_import import import_transcript

    cwd = Path(repo_path) if repo_path else Path.cwd()
    report = import_transcript(Path(transcript), repo_path=cwd, write=write, ended=ended)
    if as_json:
        click.echo(json.dumps(report.to_dict(), indent=2))
        return
    if report.status == "not_a_transcript":
        raise click.ClickException(f"{transcript} is not a Claude Code session transcript.")
    if report.status == "already_recorded":
        click.echo(f"Session {report.session_id} already has a Receipt here: {', '.join(report.existing)}. Nothing written.")
        return
    entry = report.entry or {}
    capture = entry.get("capture") or {}
    click.echo(f"{'Wrote' if write else 'Would write'} reconstructed Receipt {report.receipt_id} for session {report.session_id}.")
    click.echo(
        f"  agent: claude_code  tool calls: {capture.get('tool_call_count')}  prompts: {capture.get('prompt_count')}  "
        f"turns: {capture.get('turn_count')}  models: {', '.join(capture.get('models_seen') or []) or 'unknown'}"
    )
    for line in _transcript_usage_lines(entry):
        click.echo(line)
    click.echo(f"  session: {_transcript_session_line(capture)}  git state: not observed")
    reasons = [r if isinstance(r, str) else str(r.get("kind")) for r in (capture.get("completeness") or {}).get("reasons") or []]
    click.echo(f"  completeness: partial ({', '.join(reasons)})")
    if not write:
        click.echo("Dry run: re-run with --write to record it. Reconstructed evidence stays labelled as such.")


def _transcript_usage_lines(entry: dict) -> list[str]:
    """Tokens (with cache reads/writes), the cost estimate and one line per model, in plain words."""
    capture = entry.get("capture") or {}
    if entry.get("tokens_provenance") is None:
        return ["  tokens: not recorded  cost: not recorded"]
    split = capture.get("cache_creation_split") or {}
    lines = [
        f"  tokens: input {entry['prompt_tokens']:,}  output {entry['completion_tokens']:,}  "
        f"cache read {entry['cache_read_tokens']:,}  cache write {entry['cache_creation_tokens']:,} "
        f"(1h: {int(split.get('1h') or 0):,})  from {capture.get('usage_messages', 0):,} API message(s)"
    ]
    cost = entry.get("estimated_cost")
    lines.append(f"  cost: {_usd(cost)} estimate at official list rates" if isinstance(cost, (int, float))
                 else f"  cost: not recorded ({capture.get('cost_not_recorded_reason') or 'unknown'})")
    for model, row in (capture.get("usage_by_model") or {}).items():
        model_cost = row.get("cost_usd")
        priced = f"{_usd(model_cost)} est." if isinstance(model_cost, (int, float)) else "cost unknown"
        lines.append(f"    {model}: {row.get('messages', 0):,} message(s), {priced}")
    return lines


def _usd(value: float) -> str:
    """Dollars; four decimals under $1 so a small model's share never reads as $0.00."""
    return f"${value:,.2f}" if value >= 1 else f"${value:.4f}"


def _transcript_session_line(capture: dict) -> str:
    ended_by = (capture.get("reconstructed") or {}).get("ended_by")
    if ended_by == "operator_flag":
        return "ended (--ended; end not observed)"
    if ended_by == "idle_threshold":
        return "ended (idle 30+ minutes; end not observed)"
    return "may still be running (active in the last 30 minutes; pass --ended once it has finished)"




@import_group.command("claude-commit")
@click.argument("rev", required=False, default="HEAD")
@click.option("--transcript", type=click.Path(path_type=Path, dir_okay=False), default=None,
              help="The committing agent's transcript (default: found from $CLAUDE_CODE_SESSION_ID).")
@click.option("--session", "session_id", default=None, help="Claude Code session id (default: $CLAUDE_CODE_SESSION_ID).")
@click.option("--since", default=None, metavar="COMMIT|TIME",
              help="Start of the work (default: where the session's previous captured commit ended).")
@click.option("--repo", "repo_path", type=click.Path(exists=True, file_okay=False), default=None,
              help="Repository the commit is in (default: current directory).")
@click.option("--write", is_flag=True, default=False, help="Record the Receipt; the default is a dry run.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output.")
def import_claude_commit(rev: str, transcript: Path | None, session_id: str | None, since: str | None,
                         repo_path: str | None, write: bool, as_json: bool) -> None:
    """A Receipt for one commit, rebuilt from the Claude Code session that made it.

    For sessions that ran without Openshard's hooks (Claude Code on the web,
    a cloud container): the agent, model, owner, prompts, tool calls, tokens
    and their list-rate cost come from the transcript for the work since the
    session's previous captured commit; the commit, its files and line counts
    from git. Synced, it is the Receipt the commit's CI checks attach to.
    """
    from openshard.adapters.commit_capture import CaptureUnavailable, capture_commit

    cwd = Path(repo_path) if repo_path else Path.cwd()
    try:
        report = capture_commit(cwd, rev=rev, session_id=session_id, transcript=transcript, since=since, write=write)
    except CaptureUnavailable as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(report.to_dict(), indent=2))
        return
    if report.status == "already_recorded":
        click.echo(f"Commit {report.commit[:7]} already has its Receipt here ({report.receipt_id}). Nothing written.")
        return
    entry = report.entry or {}
    capture = entry.get("capture") or {}
    click.echo(f"{'Wrote' if write else 'Would write'} Receipt {report.receipt_id} for commit {report.commit[:7]} "
               f"(session {report.session_id}).")
    click.echo(f"  task: {entry.get('task_title')}")
    click.echo(f"  owner: {entry.get('owner') or 'not recorded'}  model: {entry.get('execution_model')}  "
               f"prompts: {capture.get('prompt_count')}  tool calls: {capture.get('tool_call_count')} "
               f"({capture.get('tool_failure_count')} failed)")
    for line in _transcript_usage_lines(entry):
        click.echo(line)
    click.echo(f"  files: {len(entry.get('files_detail') or [])}  lines: +{entry.get('lines_added')} "
               f"-{entry.get('lines_removed')}  window: {report.window.get('since') or 'session start'} to "
               f"{report.window.get('until')}")
    if not write:
        click.echo("Dry run: re-run with --write to record it, then `openshard sync now`.")
