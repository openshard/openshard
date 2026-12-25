"""Reading the run history for the commands that show it."""

from __future__ import annotations

from pathlib import Path


def load_run_entries(log_path: Path) -> list[dict]:
    """Every well-formed record in *log_path*, oldest first (see history.store).

    Thin alias over the canonical loader so each CLI reader agrees on what a
    record is and which one is latest. Read as stored (``coerce=False``): the
    receipt renderers whitelist what they print, and the proof/quality layer
    must see a persisted blocked field to be able to flag the record unsafe.
    """
    from openshard.history.store import load_history

    return load_history(log_path, coerce=False)


def load_latest_run(log_path: Path, *, numbered: bool = False) -> tuple[int | None, dict] | None:
    """The last of :func:`load_run_entries` without parsing the rest (see ``history.store.newest_record``)."""
    from openshard.history.store import newest_record

    return newest_record(log_path, numbered=numbered)
