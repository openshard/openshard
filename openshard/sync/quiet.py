"""Remember which repositories had nothing left to send, so the timer can skip them.

A pass that ended with nothing sent, waiting or stopped can only end differently once
a file it reads changes, or a provider it may ask does. ``quiet_mark`` identifies those
files; a file that was only just written has no mark, so it is looked at again.
"""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openshard.adapters.cursor_usage import ENV_ADMIN_API_KEY, ENV_API_KEY
from openshard.history.jsonl_store import _redo_path
from openshard.history.locate import HISTORY_RELPATH
from openshard.history.store import _settled_stamp
from openshard.history.usage_evidence import usage_path
from openshard.sync.config import PlatformLink
from openshard.sync.known_records import KnownRecords
from openshard.sync.outbox import outbox_path
from openshard.verification.post_session import ATTESTATIONS_FILENAME

if TYPE_CHECKING:
    from openshard.sync.client import FlushReport

_PROVIDER_ENV = ("OPENSHARD_CODEX_USAGE", ENV_API_KEY, ENV_ADMIN_API_KEY)


def may_ask_provider(env: dict | os._Environ) -> bool:
    """Whether a pass may ask a provider for later usage: then never skip it, and give it the whole history."""
    return any(env.get(name) for name in _PROVIDER_ENV)


def quiet_mark(
    root: Path, link: PlatformLink, env: dict | os._Environ, now: datetime | None
) -> tuple[Any, ...] | None:
    """What a pass over *root* depends on, or None when it must not be skipped.

    Includes the date, so every repository still gets one full pass a day.
    """
    if may_ask_provider(env):
        return None
    history = root / HISTORY_RELPATH
    stamps = []
    for path in (history, outbox_path(root), history.with_name(ATTESTATIONS_FILENAME), usage_path(root)):
        stamp = _settled_stamp(path)
        if stamp is None and (os.path.lexists(path) or _redo_path(path).exists()):
            return None
        stamps.append(stamp)
    return link.endpoint, link.organisation_id, (now or datetime.now(UTC)).date(), *stamps


class QuietRepos:
    """The last pass of each repository that left nothing to do, held in memory only."""

    def __init__(self) -> None:
        self._held: dict[Path, tuple[tuple[Any, ...], FlushReport]] = {}
        self._records: dict[Path, KnownRecords] = {}

    def records(self, root: Path) -> KnownRecords:
        """What earlier passes read of *root*'s history."""
        return self._records.setdefault(root, KnownRecords())

    def report(self, root: Path, current: tuple[Any, ...] | None) -> FlushReport | None:
        """The report of the last pass when *root* is still exactly as that pass left it."""
        held = self._held.pop(root, None)
        if held is None or current is None or held[0] != current:
            return None
        self._held[root] = held
        return replace(held[1], unbuildable_receipts=[])

    def remember(self, root: Path, before: tuple[Any, ...] | None, report: FlushReport) -> None:
        """Keep *report* if it left nothing to do. *before* was taken before the pass read anything."""
        if before is None or report.stopped is not None:
            return
        busy = (
            report.pending, report.in_progress, report.unbuildable,
            report.sent, report.evidence_sent, report.usage_sent, report.usage_pending,
            report.evidence_unsupported, report.usage_unsupported,
        )
        if not any(busy):
            self._held[root] = (before, report)
