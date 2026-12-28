"""``openshard wrap``: run an outside agent and record a Receipt for it."""

from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

import click


@click.group("wrap")
def wrap_group() -> None:
    """Wrap an external AI coding command and record a Shard receipt automatically."""


@wrap_group.command("claude")
@click.option("--task", required=True, help="Task description given to Claude Code.")
@click.option("--model", default=None, help="Model used (e.g. claude-sonnet-4-6). Default: unknown.")
@click.option(
    "--repo-path", "repo_path", default=None, type=click.Path(),
    help="Repository path (default: current directory).",
)
@click.option("--dry-run", is_flag=True, default=False, help="Print the Shard without writing it. Does NOT run the subprocess.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Machine-readable output after run.")
@click.option(
    "--shard",
    "shard_id",
    default=None,
    help=(
        "Attach this wrap as another attempt on an existing Shard. Must "
        "reference a Shard ID from a previous run."
    ),
)
@click.option(
    "--task-id",
    "task_id",
    default=None,
    help=(
        "Attach this wrap's receipt to an explicitly declared engineering "
        "task. Must be a task id from 'openshard task new'."
    ),
)
@click.argument("command", nargs=-1, required=True)
def wrap_claude(
    task: str,
    model: str | None,
    repo_path: str | None,
    dry_run: bool,
    as_json: bool,
    shard_id: str | None,
    task_id: str | None,
    command: tuple[str, ...],
) -> None:
    """Wrap a Claude Code command and record an OpenShard receipt automatically.

    Captures git state before, runs the command with full passthrough, diffs
    git state after, and creates the receipt automatically.
    OpenShard did not control this run: verification, cost, and model
    details are not recorded unless explicitly provided.

    Example:

      openshard wrap claude --task "Fix the auth service" -- claude "fix auth"
    """
    from openshard.adapters.wrap_exec import (
        build_wrap_entry,
        capture_pre_run_state,
        run_wrapped_command,
        write_wrap_entry,
    )
    from openshard.history.run_attempt import UnknownShardError, resolve_shard_for_attempt
    from openshard.history.store import history_holding
    from openshard.history.task_identity import is_task_id

    cwd = Path(repo_path) if repo_path else Path.cwd()
    cmd = list(command)

    if task_id is not None and not is_task_id(task_id):
        raise click.UsageError(
            f"--task-id {task_id!r} is not a well-formed task id "
            "(expected 'task_' + UUIDv7 from 'openshard task new')."
        )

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

    if dry_run:
        # Build a fake pre-state without running the subprocess.
        pre_state = {
            "git_branch": None,
            "git_head_commit_hash": None,
            "git_dirty": False,
            "captured_at": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        entry = build_wrap_entry(
            task,
            model=model,
            pre_state=pre_state,
            exit_code=0,
            repo_path=cwd,
            shard_id=shard_id,
            attempt_number=attempt_number,
            run_index=run_index,
            task_id=task_id,
        )
        click.echo(json.dumps(entry, indent=2))
        return

    # Proactive wrap: capture → run → diff → record.
    pre_state = capture_pre_run_state(cwd)
    cmd_display = " ".join(cmd)
    click.echo(f"Running: {cmd_display}")

    exit_code = run_wrapped_command(cmd)

    entry = build_wrap_entry(
        task,
        model=model,
        pre_state=pre_state,
        exit_code=exit_code,
        repo_path=cwd,
        shard_id=shard_id,
        attempt_number=attempt_number,
        run_index=run_index,
        task_id=task_id,
    )

    write_wrap_entry(entry, cwd)

    if as_json:
        click.echo(json.dumps(entry, indent=2))
    else:
        click.echo(f"Wrapped Claude Code receipt. Shard: {entry.get('shard_id')}")
        click.echo("OpenShard did not control this run.")

    if exit_code != 0:
        sys.exit(exit_code)
