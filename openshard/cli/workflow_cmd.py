"""Inspect explicitly correlated work without changing sealed Receipts."""

from __future__ import annotations

import json

import click


@click.group("workflow")
def workflow_group() -> None:
    """Inspect work linked by an explicit task identity."""


@workflow_group.command("timeline")
@click.option("--task-id", required=True, help="Explicit task identity; never inferred.")
@click.option("--herdr-terminal", default=None, help="Only Receipts declaring this Herdr terminal id.")
@click.option("--repo-path", type=click.Path(), default=None)
def timeline(task_id: str, herdr_terminal: str | None, repo_path: str | None) -> None:
    """Print the local run/Receipt links as JSON; links are declared, not proof."""
    from openshard.cli.ingest import _repo_root
    from openshard.history.correlation import workflow_timeline
    from openshard.history.store import history_holding

    root = _repo_root(repo_path, False)
    try:
        rows = workflow_timeline(
            history_holding(root / ".openshard" / "runs.jsonl", task_id), task_id=task_id, herdr_terminal=herdr_terminal)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps({"task_id": task_id, "runs": rows}, indent=2))
