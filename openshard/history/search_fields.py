"""The text ``history.query.search_history`` may look at, read from a record without building its Receipt.

A search reads every record. Building each Receipt to take seven short fields
from it made the first search of a long history the slowest question an agent
could ask.
"""

from __future__ import annotations

from openshard.history.brief_records import BriefRecord
from openshard.history.receipt_identity import stored_receipt_id
from openshard.history.shard import control_evidence_view, derive_shard_identity
from openshard.history.shard_contract import recorded_checks, short_task
from openshard.history.shard_schema import coerce_shard_entry
from openshard.history.store import _parse_record
from openshard.history.task_identity import stored_task_id
from openshard.history.verification import derive_verification


def _opened(entry: dict) -> dict:
    """The coerced record behind *entry*, without its events when no searched field is derived from them.

    Its integrity is not checked: no searched field shows it.
    """
    if not isinstance(entry, BriefRecord):
        return entry
    parsed = _parse_record(entry.line.decode("utf-8"))
    assert parsed is not None  # these exact bytes were parsed when the brief was made
    if parsed.get("verification") is not None:  # else ``derive_verification`` reads the events
        parsed.pop("events", None)
    return coerce_shard_entry(parsed, stamp_hash=False)


def search_fields(entry: dict, shard_id: str) -> dict[str, str]:
    """The searchable fields of the Receipt ``build_shard_receipt`` makes from *entry*, lower-cased, by name."""
    record = control_evidence_view(_opened(entry))
    task = record.get("task") or ""
    fields = {
        "task_short": short_task(task),
        "task_full": task,
        "shard_id": shard_id,
        "receipt_id": stored_receipt_id(record),
        "task_id": stored_task_id(record),
        "agent": derive_shard_identity(record)[0],
        "status": recorded_checks(record, derive_verification(record))[1],
    }
    return {name: (value or "").lower() for name, value in fields.items()}


__all__ = ["search_fields"]
