"""Reading the run history for the commands that show it."""

from __future__ import annotations

from pathlib import Path

from openshard.history.store import newest_numbered_records as newest_numbered_records

_LOG_PATH = Path(".openshard") / "runs.jsonl"


def load_run_entries(log_path: Path, limit: int | None = None) -> list[dict]:
    """Every well-formed record in *log_path*, oldest first (see history.store), or the last *limit* (1 or more).

    Thin alias over the canonical loader so each CLI reader agrees on what a
    record is and which one is latest. Read as stored (``coerce=False``): the
    receipt renderers whitelist what they print, and the proof/quality layer
    must see a persisted blocked field to be able to flag the record unsafe.
    """
    from openshard.history.store import load_history, newest_records

    return load_history(log_path, coerce=False) if limit is None else newest_records(log_path, limit)


def load_latest_run(log_path: Path, *, numbered: bool = False) -> tuple[int | None, dict] | None:
    """The last of :func:`load_run_entries` without parsing the rest (see ``history.store.newest_record``)."""
    from openshard.history.store import newest_record

    return newest_record(log_path, numbered=numbered)
