"""Deliver the events the Claude plugin's capture script wrote to disk.

The script writes every event to a spool file before anything else, then runs
``openshard hooks claude-spool``. An event's file is removed only once capture
has accepted it, so a hook that times out, a crash or a failed delivery leaves
the event for the next attempt instead of losing it.

* One drainer at a time, under an operating-system file lock that is released
  when its process dies: a killed hook can never block later ones.
* Files are delivered in name order (the script names them by arrival time).
  A failed delivery stops the pass, so later events never overtake it.
* A pass is bounded, because Claude stops a hook after a few seconds. When
  events remain and the pass made progress, one detached process continues.
* An event that keeps failing is moved to ``plugin-spool-failed`` beside the
  spool after ``MAX_ATTEMPTS`` tries: kept for inspection, no longer in the way.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path

PASS_SECONDS = 4.0
MAX_ATTEMPTS = 5
_LOCK_SECONDS = 1.0
_ATTEMPTS_SUFFIX = ".attempts"

Deliver = Callable[[bytes, Mapping[str, str]], str]


def _deliver(raw: bytes, env: Mapping[str, str]) -> str:
    from openshard.adapters.claude_user_hooks import run_user_scope_hook

    return run_user_scope_hook(io.BytesIO(raw), env=env)


def _failed(outcome: str) -> bool:
    labels = outcome.split(": ", 1)[-1].split(", ")
    return "error" in labels or outcome.startswith("skipped: could not")


def pending(spool: Path) -> list[Path]:
    """Complete events, oldest first. A name starting with a dot is still being written."""
    try:
        return sorted(p for p in spool.iterdir() if p.is_file() and not p.name.startswith("."))
    except OSError:
        return []


def _attempts_path(event: Path) -> Path:
    return event.with_name(f".{event.name}{_ATTEMPTS_SUFFIX}")


def _record_failure(event: Path) -> None:
    counter = _attempts_path(event)
    try:
        tries = int(counter.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        tries = 0
    if tries + 1 < MAX_ATTEMPTS:
        counter.write_text(str(tries + 1), encoding="utf-8")
        return
    aside = event.parent.with_name(event.parent.name + "-failed")
    aside.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.replace(event, aside / event.name)
    counter.unlink(missing_ok=True)


def _drain_locked(spool: Path, env: Mapping[str, str], deadline: float, deliver: Deliver) -> tuple[int, bool]:
    """``(delivered, stopped_early)`` for one locked pass."""
    done = 0
    while events := pending(spool):
        for event in events:
            if time.monotonic() >= deadline:
                return done, True
            raw = event.read_bytes()
            try:
                failed = _failed(deliver(raw, env))
            except Exception:  # noqa: BLE001 - observational: keep the event, never fail the session
                failed = True
            if failed:
                _record_failure(event)
                return done, True
            event.unlink(missing_ok=True)
            _attempts_path(event).unlink(missing_ok=True)
            done += 1
    return done, False


def drain(
    spool: Path, env: Mapping[str, str], *, seconds: float = PASS_SECONDS, deliver: Deliver = _deliver
) -> tuple[int, int]:
    """Deliver what is waiting in *spool*. Returns ``(delivered, still_waiting)``. Never raises."""
    from openshard.history.jsonl_store import LockTimeoutError, history_file_lock

    deadline = time.monotonic() + seconds
    done = 0
    try:
        stopped = False
        # Looked at again after the lock is released: an event written while this
        # pass was finishing belongs to a hook that may have given up on the lock.
        while pending(spool) and not stopped:
            with history_file_lock(spool.with_name(spool.name + "-drain"), timeout=_LOCK_SECONDS):
                count, stopped = _drain_locked(spool, env, deadline, deliver)
            done += count
    except (LockTimeoutError, OSError):
        pass  # another drainer has them, or the disk refused: the events stay
    return done, len(pending(spool))


def continue_detached(spool: Path, env: Mapping[str, str]) -> None:
    """Carry on in a process that outlives this hook. Best effort: the next event also resumes."""
    try:
        subprocess.Popen(
            [sys.executable, "-P", "-m", "openshard.cli.entrypoint", "hooks", "claude-spool", str(spool)],
            env=dict(env), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, close_fds=True,
        )
    except OSError:
        pass


def run(spool: Path, env: Mapping[str, str]) -> str:
    done, left = drain(spool, env)
    if done and left:
        continue_detached(spool, env)
    return f"delivered {done}, waiting {left}"


__all__ = ["MAX_ATTEMPTS", "PASS_SECONDS", "continue_detached", "drain", "pending", "run"]
