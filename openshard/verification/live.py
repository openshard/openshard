"""Is Openshard checking this Receipt right now? And if a check is waiting, start it.

Work that was not committed is re-run once the chat goes quiet
(``verification/settle``, ten minutes by default), so a person who asks for
their Receipt straight after the agent finishes used to be told "No checks
recorded" for ten minutes. Asking for the Receipt is the signal that they
want the answer: ``openshard last`` starts the waiting run at once and says it
is running.

It only ever starts the run that capture had already scheduled, under the same
settings: nothing when automatic checks are off, nothing while the agent is
still in a turn, and never twice for one Receipt.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from openshard.history.jsonl_store import LockTimeoutError, history_file_lock

# A detached check takes a moment to start before it holds the lock.
_STARTING_SECONDS = 10.0


def start_waiting_check(repo_root: Path, entry: dict, *, spawner: Any = None) -> bool:
    """Start the re-run capture is holding back for *entry*. Returns whether one started."""
    from openshard.verification import settle

    ref = entry.get("receipt_id") or entry.get("run_id")
    return isinstance(ref, str) and bool(ref) and settle.start_now(repo_root, ref, spawner=spawner)


def _checked(entry: dict, attestations: list[dict]) -> bool:
    from openshard.verification.post_session import KIND_POST_SESSION, evidence_for_entry

    return any(item.get("kind") == KIND_POST_SESSION for item in evidence_for_entry(entry, attestations))


def _just_requested(directory: Path, ref: str) -> bool:
    try:
        return any(ref in p.name and time.time() - p.stat().st_mtime < _STARTING_SECONDS for p in directory.iterdir())
    except OSError:
        return False


def _running(state: Path) -> bool:
    if not state.with_name(state.name + ".lock").is_file():
        return False
    try:
        with history_file_lock(state, timeout=0.05):
            return False
    except LockTimeoutError:
        return True


def check_in_progress(repo_root: Path, entry: dict) -> bool:
    """Whether an automatic check is running and *entry* has no Openshard result yet. Never raises."""
    from openshard.verification.post_session import load_attestations

    ref = entry.get("receipt_id") or entry.get("run_id")
    history = repo_root / ".openshard"
    try:
        if not isinstance(ref, str) or not ref or _checked(entry, load_attestations(history, entry)):
            return False
        return _just_requested(history / "verify-requests", ref) or _running(history / "verify-commit.state")
    except (OSError, ValueError):
        return False


__all__ = ["check_in_progress", "start_waiting_check"]
