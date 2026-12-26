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
from openshard.history.store import _parse_record, coerced_record, settled_read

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

    __slots__ = ("key", "line")
    key: bytes  # digest of ``line``
    line: bytes


def _parts(name: str, value: Any) -> Any:
    """*value* of field *name* without what no reader looks at. Other shapes are kept as they are."""
    if isinstance(value, dict) and name in _PARTS:
        return {k: _parts(k, value[k]) for k in _PARTS[name] if k in value}
    if isinstance(value, list) and name in _ITEM_PARTS:
        keep = _ITEM_PARTS[name]
        return [{k: item[k] for k in keep if k in item} if isinstance(item, dict) else item for item in value]
    return value


def _brief(parsed: dict, line: bytes, key: bytes, strings: dict[str, str]) -> BriefRecord:
    # Coercion treats each top-level field on its own, so coercing these few
    # gives them the values they have in the whole coerced record.
    coerced = coerce_shard_entry({k: v for k, v in parsed.items() if k in BRIEF_FIELDS}, stamp_hash=False)
    record = BriefRecord()
    for name, value in coerced.items():
        if name in BRIEF_FIELDS:
            value = _parts(name, value)
            record[name] = strings.setdefault(value, value) if isinstance(value, str) else value
    record.key, record.line = key, line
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

    Only a line whose bytes were not there on the last load is parsed, and
    the lines the file still starts with are only compared.
    """

    def __init__(self) -> None:
        self._records: list[BriefRecord] = []

    def _read(self, runs_path: Path) -> tuple[list[BriefRecord], str]:
        """The records of the last load the file still starts with, and the text after them."""
        same: list[BriefRecord] = []
        with runs_path.open("rb") as fh:
            at = 0
            for record in self._records:
                size = len(record.line) + 1
                raw = fh.read(size)
                if raw.endswith(b"\r"):  # Windows ends a line with \r\n
                    raw += fh.read(1)
                    size += 1
                if len(raw) != size or not raw.endswith(b"\n") or not raw.startswith(record.line):
                    break
                same.append(record)
                at += size
            fh.seek(at)
            return same, fh.read().decode("utf-8")

    def load(self, runs_path: Path) -> list[dict]:
        """One ``BriefRecord`` for each record ``load_history`` would return, in the same order."""
        previous = {record.key: record for record in self._records}
        try:
            if not runs_path.exists():
                self._records = []
                return []
            records, text = settled_read(runs_path, self._read)
        except OSError:
            self._records = []
            return []
        lines = text.splitlines()
        del text
        strings: dict[str, str] = {}
        lines.reverse()
        while lines:  # let go of each line's text as its bytes are kept
            line_text = lines.pop()
            line = line_text.encode("utf-8")
            key = hashlib.sha256(line).digest()
            record = previous.get(key)
            if record is None:
                parsed = _parse_record(line_text)
                if parsed is None:
                    continue
                record = previous[key] = _brief(parsed, line, key, strings)
            records.append(record)
        self._records = records
        return list(records)


__all__ = ["BRIEF_FIELDS", "SETTLED_SECONDS", "BriefRecord", "BriefRecords", "file_fingerprint", "whole_record"]
