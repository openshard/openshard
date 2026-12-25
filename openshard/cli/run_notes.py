"""Short lines the run and apply commands print when something was *not* done or is not evidence."""
from __future__ import annotations

import json

import click


def echo_not_evidence(files: list | None, written: bool, validator_result: dict | None, detail: str) -> None:
    """Below the Receipt: files that were only proposed, and a second model's opinion."""
    if files and not written:
        n = len(files)
        click.echo(f"\nProposed {n} file{'s' if n != 1 else ''}; nothing was written. Use --write to write them.")
    if validator_result is not None and detail == "default":  # --more and --full print its details
        click.echo(f"\nSecond model's review: {validator_result.get('verdict', '?')} (an opinion, not a check)")


def echo_nothing_applied(run_id: str, receipt_id: str | None, skipped: list[str], *, as_json: bool = False) -> None:
    """Every file of a verified run was refused: the repository is unchanged and the result is still there."""
    if as_json:
        click.echo(json.dumps({"run_id": run_id, "receipt_id": receipt_id, "applied": [], "skipped": skipped,
                               "commit": None, "bound_verification": None}, indent=2))
        return
    click.echo(f"  Nothing was applied from run {run_id}; its verified result is kept.")
    if skipped:
        click.echo(f"  Not approved, or refused by policy: {', '.join(skipped)}")
    click.echo(f"  Apply later with: openshard osn apply {run_id} [--commit]")
