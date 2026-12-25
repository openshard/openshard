"""Failures Openshard survives, kept where somebody can find them.

Capture must never break the agent it watches, so its background work catches
every error and carries on. Until now that also threw the error away: a Receipt
that never uploaded left nothing to look at. Each place that carries on now
notes it here, and ``openshard doctor`` shows it.

Kept in ``<OPENSHARD_HOME>/trouble.json``: the kind of work, how many times, the
first and last time, and the error's type with the line of our own code it came
from. Never its message, which can hold a path or a prompt. Never raises.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from openshard.util.home import openshard_home

FILENAME = "trouble.json"
RECENT_SECONDS = 7 * 24 * 3600
_MAX_KINDS = 40
_PACKAGE = Path(__file__).resolve().parent.parent

# What each kind of work means to the person reading doctor.
WORDS = {
    "capture": "recording an agent's session",
    "upload": "sending Receipts to the dashboard",
    "cloud_capture": "sending a cloud session",
    "cloud_capture_refused": "sending a cloud session (the dashboard refused this credential)",
    "cloud_capture_limit": "sending a session's later Receipts (one session can send 500)",
    "check": "re-running checks",
    "background_start": "starting background work",
}

# What to do about a kind of trouble, when there is one thing to do.
FIXES = {
    "cloud_capture_refused": "rebuild the plugin for the organisation the credential was created in: "
                             "openshard plugin claude --token-file <file> --org <organisation>",
    "cloud_capture_limit": "start a new session; the Receipts that were not sent are still on this machine",
}


LIMIT_KIND = "cloud_capture_limit"


class SessionReceiptLimit(Exception):
    """One session made more Receipts than the dashboard takes from a session."""


class CaptureRefused(Exception):
    """The dashboard answered that this credential may not add capture evidence to this organisation."""


def _path(env: dict | os._Environ | None) -> Path:
    return Path(openshard_home(env)) / FILENAME


def _origin(exc: BaseException) -> str:
    """``client.py:412``: the innermost line of Openshard's own code."""
    import traceback  # deferred: only when something failed

    ours = [f for f in traceback.extract_tb(exc.__traceback__) if Path(f.filename).is_relative_to(_PACKAGE)]
    return f"{Path(ours[-1].filename).name}:{ours[-1].lineno}" if ours else ""


def read_trouble(env: dict | os._Environ | None = None) -> dict[str, dict]:
    try:
        raw = json.loads(_path(env).read_text(encoding="utf-8"))
        return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def note_trouble(kind: str, exc: BaseException, env: dict | os._Environ | None = None) -> None:
    """Record that *kind* of work failed with *exc* and carried on. Never raises."""
    try:
        now = int(time.time())
        origin = _origin(exc)
        key = f"{kind}:{type(exc).__name__}:{origin}"
        seen = read_trouble(env)
        old = seen.pop(key, {})
        seen[key] = {"kind": kind, "error": type(exc).__name__, "at": origin, "count": int(old.get("count") or 0) + 1,
                     "first": old.get("first") or now, "last": now}
        path = _path(env)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Its own temporary name: several hooks can fail at once, and the last whole file wins.
        tmp = path.with_name(f"{FILENAME}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(json.dumps(dict(list(seen.items())[-_MAX_KINDS:])), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - noting a failure must never cause another
        return


def clear_trouble(kind: str, env: dict | os._Environ | None = None) -> None:
    """Forget *kind*: the work it names has since succeeded. Never raises."""
    try:
        seen = read_trouble(env)
        kept = {k: v for k, v in seen.items() if v.get("kind") != kind}
        if len(kept) == len(seen):
            return
        path = _path(env)
        tmp = path.with_name(f"{FILENAME}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(json.dumps(kept), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - forgetting a failure must never cause another
        return


@contextmanager
def carry_on(kind: str, env: dict | os._Environ | None = None) -> Iterator[None]:
    """Run a block that must never stop its caller: a failure is noted, and the caller goes on."""
    try:
        yield
    except Exception as exc:  # noqa: BLE001 - the one place that decides to survive, and always says so
        note_trouble(kind, exc, env)


def recent_trouble(env: dict | os._Environ | None = None, *, now: float | None = None) -> list[dict]:
    """What failed in the last week, newest first."""
    since = (time.time() if now is None else now) - RECENT_SECONDS
    rows = [r for r in read_trouble(env).values() if isinstance(r.get("last"), int) and r["last"] >= since]
    return sorted(rows, key=lambda r: -r["last"])


def _ago(seconds: float) -> str:
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {word}{'' if n == 1 else 's'} ago"
    return "just now"


def trouble_lines(rows: list[dict], *, now: float | None = None) -> list[str]:
    """``sending Receipts to the dashboard failed 3 times, last 2 hours ago (OSError, client.py:412)``."""
    current = time.time() if now is None else now
    out = []
    for r in rows:
        n = int(r.get("count") or 1)
        where = ", ".join(str(x) for x in (r.get("error"), r.get("at")) if x)
        line = (f"{WORDS.get(str(r.get('kind')), 'background work')} failed {'once' if n == 1 else f'{n} times'}, "
                f"last {_ago(current - r['last'])} ({where})")
        fix = FIXES.get(str(r.get("kind")))
        out.append(f"{line}. Fix: {fix}" if fix else line)
    return out


__all__ = ["CaptureRefused", "FIXES", "LIMIT_KIND", "SessionReceiptLimit", "carry_on", "clear_trouble",
           "note_trouble", "read_trouble", "recent_trouble", "trouble_lines"]
