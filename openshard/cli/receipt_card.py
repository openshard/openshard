"""Paint the Receipt card (``history/receipt_card``) for ``openshard last``.

Colour only on a terminal that wants it: plain text when output is piped,
``NO_COLOR`` is set or ``TERM`` is ``dumb``.
"""

from __future__ import annotations

import os
import shutil
import sys
from typing import TYPE_CHECKING

import click

from openshard.history.receipt_card import _ASCII, Line, build_card

if TYPE_CHECKING:
    from openshard.history.shard_contract import ShardReceipt

# Plain blue and dark red are close to invisible on black in Mac Terminal, iTerm2 and
# Windows Terminal, so red is the bright one and no words depend on blue.
_COLOURS = {"good": "green", "warn": "yellow", "bad": "bright_red", "info": "cyan"}


def _wants_colour() -> bool:
    return not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb" and sys.stdout.isatty()


def _paint(line: Line) -> str:
    out = []
    for text, tone in line:
        words = tone.split()
        colour = next((_COLOURS[w] for w in words if w in _COLOURS), None)
        bold = True if "strong" in words else None
        dim = True if "muted" in words or "head" in words else None
        out.append(click.style(text, fg=colour, bold=bold, dim=dim) if text.strip() and (colour or bold or dim) else text)
    return "".join(out).rstrip()


def echo_card(entry: dict, receipt: ShardReceipt, *, signature: str | None = None, post: dict | None = None,
              checking: bool = False) -> None:
    """Print *receipt* as the Receipt v2 card."""
    from openshard.history.shard_contract import _UNICODE_OK
    from openshard.history.shard_quality import build_shard_quality_summary

    unsafe = build_shard_quality_summary(entry, receipt, post_session_verification=post)["unsafe_findings_count"]
    colour = _wants_colour()
    columns = shutil.get_terminal_size().columns if sys.stdout.isatty() else None
    click.echo()
    for line in build_card(receipt, signature=signature, unsafe_findings=unsafe, checking=checking, columns=columns):
        text = _paint(line) if colour else "".join(part for part, _tone in line).rstrip()
        click.echo(text if _UNICODE_OK else text.translate(_ASCII), color=colour)


def echo_proof_line(entry: dict, receipt: ShardReceipt, post: dict | None) -> None:
    """One proof-quality line for the detailed views, derived from the Shard Proof Contract."""
    from openshard.history.shard_quality import build_shard_quality_summary
    from openshard.history.verification_truth import INTEGRITY_MISMATCH_NOTICE

    quality = build_shard_quality_summary(entry, receipt, post_session_verification=post)
    click.echo(f"Proof: {quality['status']}")
    if quality["unsafe_findings_count"] > 0:
        click.echo(f"Unsafe findings: {quality['unsafe_findings_count']}")
    if receipt.integrity_status == "mismatch":
        click.echo(f"Integrity: {INTEGRITY_MISMATCH_NOTICE}")


def echo_verification_view(entry: dict, index: int | None, post: dict | None) -> None:
    """Work / verification / evidence / capture as separate facts, with the evidence history.

    Shown for an externally captured session and for any Receipt that later
    evidence (an ``openshard verify`` re-run, CI) was attached to; a native
    run with neither already states all of this in its receipt.
    """
    try:
        from openshard.history.shard_contract import build_shard_receipt
        from openshard.history.verification_view import (
            build_verification_view,
            render_verification_view,
        )

        view = build_verification_view(build_shard_receipt(entry, index, post_session_verification=post))
        if view.get("work") is None and post is None:
            return
        click.echo("")
        for line in render_verification_view(view):
            click.echo(line)
    except Exception:
        return
