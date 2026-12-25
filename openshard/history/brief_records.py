"""What a long-lived reader keeps of each stored record: enough to find it, and its line.

The MCP server answers most questions from a few records, yet parsed, verified
and coerced every one before its first answer. ``BriefRecords`` parses each
line once and keeps only the fields that group, order, match and rank records
(``BRIEF_FIELDS``), plus the stored bytes. ``whole_record`` turns those bytes
into exactly the record ``load_history`` returns, for the records an answer
shows.

A ``BriefRecord`` must never be shown or used to build a Receipt: it has no
integrity verdict and most of the record is missing.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from openshard.history.shard_schema import coerce_shard_entry
from openshard.history.store import _parse_record, _read_settled, coerced_record

# Every field read from a record before it is opened with ``whole_record``.
# ``tests/test_brief_records.py`` fails when a reader uses one that is not here.
BRIEF_FIELDS: frozenset[str] = frozenset({
    # Identity, grouping, order
    "shard_id", "receipt_id", "task_id", "run_id", "timestamp", "attempt_number",
    # Repository filter
    "repo_identity", "repo_name", "workspace_path",
    # Agent label (``shard.derive_shard_identity``)
    "executor", "workflow", "adapter", "retry_triggered", "import_source", "capture",
    # Relevance: task text, paths, failed and passed checks
    "task", "files_detail", "diff_review", "final_report", "findings",
    "verification_passed", "osn_verification_contract", "review_checks",
})

# Of these larger fields, only the parts that are read.
_PARTS: dict[str, tuple[str, ...]] = {
    "capture": ("agent",),
    "diff_review": ("changed_files",),
    "final_report": ("diff_files", "findings"),
    "osn_verification_contract": ("status",),
}
_ITEM_PARTS: dict[str, tuple[str, ...]] = {
    "files_detail": ("path",),
    "findings": ("severity", "path"),
    "review_checks": ("status",),
}


class BriefRecord(dict):
    """The ``BRIEF_FIELDS`` of one record, coerced as the whole record is, and its stored line."""

    __slots__ = ("line",)
    line: bytes


def _parts(name: str, value: Any) -> Any:
    """*value* of field *name* without what no reader looks at. Other shapes are kept as they are."""
    if isinstance(value, dict) and name in _PARTS:
        return {k: _parts(k, value[k]) for k in _PARTS[name] if k in value}
    if isinstance(value, list) and name in _ITEM_PARTS:
        keep = _ITEM_PARTS[name]
        return [{k: item[k] for k in keep if k in item} if isinstance(item, dict) else item for item in value]
    return value


def _brief(parsed: dict, line: bytes, strings: dict[str, str]) -> BriefRecord:
    # Coercion treats each top-level field on its own, so coercing these few
    # gives them the values they have in the whole coerced record.
    coerced = coerce_shard_entry({k: v for k, v in parsed.items() if k in BRIEF_FIELDS}, stamp_hash=False)
    record = BriefRecord()
    for name, value in coerced.items():
        if name in BRIEF_FIELDS:
            value = _parts(name, value)
            record[name] = strings.setdefault(value, value) if isinstance(value, str) else value
    record.line = line
    return record


def whole_record(entry: dict) -> dict:
    """*entry* as ``load_history`` returns it. Anything but a ``BriefRecord`` already is."""
    if not isinstance(entry, BriefRecord):
        return entry
    parsed = _parse_record(entry.line.decode("utf-8"))
    assert parsed is not None  # these exact bytes were parsed when the brief was made
    return coerced_record(parsed)


# A file changed this recently may change again without its size or timestamp
# moving (coarse filesystem clocks, same-length in-place line updates), so it is
# read again rather than trusted.
SETTLED_SECONDS = 2.0


def file_fingerprint(path: Path) -> tuple[int, int, int] | None:
    """``(inode, size, mtime)`` of *path*, or None when there is no such file."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


class BriefRecords:
    """The records of one history file, read again on every ``load``.

    Only a line whose bytes were not there on the last load is parsed.
    """

    def __init__(self) -> None:
        self._by_line: dict[bytes, BriefRecord] = {}

    def load(self, runs_path: Path) -> list[dict]:
        """One ``BriefRecord`` for each record ``load_history`` would return, in the same order."""
        previous, self._by_line = self._by_line, {}
        try:
            if not runs_path.exists():
                return []
            lines = _read_settled(runs_path).splitlines()
        except OSError:
            return []
        strings: dict[str, str] = {}
        held: dict[bytes, BriefRecord] = {}
        records: list[dict] = []
        lines.reverse()
        while lines:  # let go of each line's text as its bytes are kept
            text = lines.pop()
            line = text.encode("utf-8")
            key = hashlib.sha256(line).digest()
            record = held.get(key) or previous.get(key)
            if record is None:
                parsed = _parse_record(text)
                if parsed is None:
                    continue
                record = _brief(parsed, line, strings)
            held[key] = record
            records.append(record)
        self._by_line = held
        return records


__all__ = ["BRIEF_FIELDS", "SETTLED_SECONDS", "BriefRecord", "BriefRecords", "file_fingerprint", "whole_record"]
