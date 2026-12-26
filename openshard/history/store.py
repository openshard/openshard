"""Canonical read and amend access to ``.openshard/runs.jsonl``.

Every CLI surface that reads history, finds "the latest Receipt", or adds
metadata to a stored record goes through this module, so all of them agree on
three things:

1. **What a record is.** A line that parses to a JSON object. Blank lines,
   malformed lines and JSON that is not an object are skipped on read and
   preserved byte-for-byte on write -- never "repaired", never re-serialized.
2. **What the latest record is.** The last such line in the file. The loader's
   final element and the amendment target are chosen by the same rule.
3. **How a record is presented.** Either as stored (``coerce=False``: the
   receipt renderers whitelist what they print, and the proof layer must see
   a persisted blocked field to flag the record unsafe) or coerced through
   :func:`openshard.history.shard_schema.coerce_shard_entry` with
   ``stamp_hash=False`` (``coerce=True``, the default for aggregate consumers:
   blocked fields stripped, defaults filled). In both modes a record written
   without a ``content_hash`` is *not* given one on read. Integrity is a
   property of what is stored, so a legacy Receipt keeps reporting
   ``Not recorded`` rather than a fabricated ``Matches``.

Amendment contract (``amend_latest_record``)
--------------------------------------------
OpenShard itself legitimately adds metadata to a Receipt after it was written
(``openshard note``, ``openshard feedback``). The stored ``content_hash`` is a
fingerprint of the record's content, so appending to the record without
re-stamping turns a truthful ``Integrity: Matches`` into a false
``Mismatch``. The canonical path therefore:

* verifies the stored hash **before** applying the change, on the persisted
  record as-is;
* applies the caller's mutation to a copy of that persisted record (the
  historical content is never re-coerced or re-shaped on the way back to
  disk);
* appends an additive ``amendments`` entry recording what was amended, when,
  by which source, and what the integrity verdict was beforehand;
* preserves the integrity *verdict* across the amendment:

  ==========  ============================================================
  before      after
  ==========  ============================================================
  valid       ``content_hash`` re-stamped over the amended content -> valid
  missing     left without a hash -> still ``Not recorded``
  mismatch    stored hash left untouched -> still ``Mismatch``
  ==========  ============================================================

  A record that already read as tampered is never quietly re-blessed, and a
  record that never carried a hash is never retroactively given one.

``receipt_id`` and ``shard_id`` are not touched: the former is a stored field
this module only ever copies through, the latter is derived from the record's
position and timestamp, neither of which an amendment changes.
"""

from __future__ import annotations

import codecs
import copy
import datetime
import hashlib
import json
import os
import time
from collections.abc import Callable, Iterator
from itertools import islice
from pathlib import Path
from typing import Any, BinaryIO, TypeVar

from openshard.history.jsonl_store import (
    _SCAN_BLOCK_BYTES,
    KeySearchUnsureError,
    _lines_from_end,
    _redo_path,
    amend_last_jsonl,
    find_last_record,
    find_records_holding,
    history_file_lock,
)
from openshard.history.shard_hash import (
    INTEGRITY_AS_STORED_FIELD,
    SHARD_HASH_FIELD,
    compute_shard_hash,
    verify_shard_hash,
)
from openshard.history.shard_schema import coerce_shard_entry

AMENDMENTS_FIELD = "amendments"
AMENDMENT_SCHEMA_VERSION = 1

# Integrity verdicts, as reported by ``verify_shard_hash``.
_INTEGRITY_VALID = "valid"


def _parse_record(line: str) -> dict | None:
    """The JSON object on *line*, or ``None`` for blank / malformed / non-object."""
    stripped = line.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


_READ_LOCK_TIMEOUT_SECONDS = 1.0


_Read = TypeVar("_Read")


def settled_read(runs_path: Path, read: Callable[[Path], _Read]) -> _Read:
    """What *read* makes of the file, run under the history lock so no in-place line update is half-seen.

    An upsert can overwrite a record's line where it is (``jsonl_store``); a
    reader without the lock could catch that line mid-write. The wait is
    bounded: on contention, or where the lock cannot be taken (a read-only
    store), the read goes ahead without it, as it always did.
    """
    try:
        with history_file_lock(runs_path, timeout=_READ_LOCK_TIMEOUT_SECONDS):
            return read(runs_path)
    except OSError:  # LockTimeoutError is an OSError too
        return read(runs_path)


def _read_settled(runs_path: Path) -> str:
    """The file's text (see :func:`settled_read`), with the line ends it has: turning Windows' into "\\n" is slow."""
    return settled_read(runs_path, lambda path: path.read_bytes().decode("utf-8"))


# Two writes this close can carry the same mtime, so a file this fresh is always read again.
_SETTLED_SECONDS = 2.0


def _settled_stamp(path: Path) -> tuple[int, ...] | None:
    """The identity, size and change times of *path*, or None when it is missing or was only just written.

    Also None while a write a crash interrupted waits to be redone, which reading under the lock does.
    """
    try:
        st = path.stat()
        if _redo_path(path).exists():
            return None
    except OSError:
        return None
    if time.time_ns() - max(st.st_mtime_ns, st.st_ctime_ns) < _SETTLED_SECONDS * 1e9:
        return None
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


class PassRecords(dict[bytes, dict]):
    """``load_history``'s *reuse* for one pass of many loads (every connected session of one flush).

    A load whose file is still the one the last load read does not read it
    again; after any change it is read again and only unchanged lines keep
    their records. Holds one file at a time. Make a new one for every pass.
    """

    def __init__(self) -> None:
        super().__init__()
        self._path: Path | None = None
        self._stamp: tuple[int, ...] | None = None  # of the file *_records* were read from
        self._reading: tuple[int, ...] | None = None  # taken before the read, so a write during it shows
        self._records: list[dict] = []

    def current(self, path: Path) -> list[dict] | None:
        """The records of *path* when it has not changed since they were read, else None: read it, then ``keep``."""
        stamp = _settled_stamp(path)
        if stamp is not None and path == self._path and stamp == self._stamp:
            return list(self._records)
        if path != self._path:
            self.clear()  # never hold two repositories' histories
        self._path, self._stamp, self._reading, self._records = path, None, stamp, []
        return None

    def keep(self, records: list[dict]) -> None:
        self._records, self._stamp = list(records), self._reading


def coerced_record(stored: dict) -> dict:
    """*stored* as ``load_history(coerce=True)`` presents it: a coerced copy that
    carries the integrity verdict of the record as stored. *stored* is not changed."""
    record = coerce_shard_entry(stored, stamp_hash=False)
    record[INTEGRITY_AS_STORED_FIELD] = verify_shard_hash(stored)["status"]
    return record


def _line_key(line: str) -> bytes:
    """Stands for *line* in ``load_history``'s *reuse*: the line itself is as large as its record."""
    return hashlib.sha256(line.encode("utf-8")).digest()


_SHARING_DEPTH = 12  # deeper values are kept as parsed, so no record can exhaust the stack


def _sharing(value: Any, strings: dict[str, str], depth: int = _SHARING_DEPTH) -> Any:
    """A copy of JSON *value* that takes every string it has in common with *strings* from there."""
    if isinstance(value, str):
        return strings.setdefault(value, value)
    if depth == 0:
        return value
    if isinstance(value, dict):
        return {strings.setdefault(k, k): _sharing(v, strings, depth - 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_sharing(item, strings, depth - 1) for item in value]
    return value


def load_history(
    runs_path: Path, *, coerce: bool = True, reuse: dict[bytes, dict] | None = None,
) -> list[dict]:
    """Return every well-formed record in *runs_path*, oldest first.

    With ``coerce=True`` records are coerced for consumers (blocked fields
    stripped, defaults filled); with ``coerce=False`` they are returned as
    stored. Neither mode gives a record a ``content_hash`` it did not carry on
    disk. Blank, malformed and non-object lines are skipped. A missing or
    unreadable file yields ``[]``. Never raises on content.

    Integrity is verified over the record **as stored**, before coercion, and
    a coerced record carries that verdict in ``_integrity_as_stored`` (see
    ``shard_hash.integrity_as_stored``). Coercion applies today's rules
    (blocked fields, metadata sanitising, defaults) to a record written under
    yesterday's, so a recompute over the coerced content can disagree with the
    stored hash although nobody edited the file; ``openshard last`` (which
    reads as stored) and the hosted sync (which reads coerced) must report the
    same verdict for the same bytes. The marker is reserved for this loader:
    one found in a stored record is discarded in both modes.

    *reuse* is for a long-lived reader (``history.query.HistoryCache``): the
    coerced records of its previous load, keyed by a digest of their stored line. A
    line that is byte-for-byte unchanged keeps its record; any other line is
    parsed, verified and coerced as usual. It is updated in place to hold the
    lines of this load only. The caller must never mutate the records. Used
    with ``coerce=True`` only. A ``PassRecords`` also skips reading an unchanged
    file.
    """
    runs_path = Path(runs_path)
    held = reuse if coerce and isinstance(reuse, PassRecords) else None
    if held is not None and (unchanged := held.current(runs_path)) is not None:
        return unchanged
    previous = dict(reuse) if reuse is not None and coerce else {}
    strings: dict[str, str] = {}
    if reuse is not None:
        reuse.clear()
    try:
        if not runs_path.exists():
            return []
        text = _read_settled(runs_path)
    except OSError:
        return []
    records: list[dict] = []
    for line in text.splitlines():
        key = _line_key(line) if reuse is not None else b""
        known = previous.get(key)
        if known is not None and reuse is not None:
            reuse[key] = known
            records.append(known)
            continue
        parsed = _parse_record(line)
        if parsed is None:
            continue
        parsed.pop(INTEGRITY_AS_STORED_FIELD, None)
        if coerce:
            record = coerced_record(parsed)
            if reuse is not None:  # kept for long: hold each repeated string once
                record = reuse[key] = _sharing(record, strings)
            records.append(record)
        else:
            records.append(parsed)
    if held is not None:
        held.keep(records)
    return records


def latest_record(runs_path: Path, *, coerce: bool = True) -> tuple[int, dict] | None:
    """The newest well-formed record and its index among well-formed records.

    The index is the record's position in :func:`load_history` -- the value
    ``shard_id`` derivation and the receipt renderers already use. ``None``
    when there is no history.
    """
    records = load_history(runs_path, coerce=coerce)
    if not records:
        return None
    return len(records) - 1, records[-1]


def newest_record(runs_path: Path, *, numbered: bool = False) -> tuple[int | None, dict] | None:
    """The last record of ``load_history(runs_path, coerce=False)``, parsing no other when it can.

    The index is the record's position there; finding it means parsing every
    line, so it is ``None`` unless something can use it: *numbered* asks for
    it, and a record with no ``shard_id`` is named by it
    (``build_shard_receipt``). The whole result is ``None`` when there is no history.
    """
    records, count = _newest(runs_path, 1, count=numbered)
    return (None if count is None else count - 1, records[0]) if records else None


def _newest(runs_path: Path, limit: int, *, count: bool | None = None) -> tuple[list[dict], int | None]:
    """The last *limit* records as ``load_history(coerce=False)`` gives them, and how many the history has.

    Read from the end of the file in one settled read. Counting means parsing
    every line, so it is done when *count* is True, never when it is None, and
    otherwise only for a record with no ``shard_id``.
    """
    def read(path: Path) -> tuple[list[dict], int | None]:
        with path.open("rb") as fh:
            records = list(islice(_from_the_end(fh), limit))[::-1]
            if count or count is False and not all(record.get("shard_id") for record in records):
                fh.seek(0)
                return records, sum(_parse_record(line) is not None for line in fh.read().decode("utf-8").splitlines())
            _check_decodes(fh)
            return records, None

    runs_path = Path(runs_path)
    try:
        return settled_read(runs_path, read) if runs_path.exists() else ([], None)
    except OSError:
        return [], None


def _from_the_end(fh: BinaryIO) -> Iterator[dict]:
    """The records of a history file, last first, each read and parsed when asked for."""
    for _, raw in _lines_from_end(fh, os.fstat(fh.fileno()).st_size, None):
        # splitlines, as load_history: it also ends a line at U+2028 and others.
        for line in reversed(raw.decode("utf-8").splitlines()):
            record = _parse_record(line)
            if record is not None:
                record.pop(INTEGRITY_AS_STORED_FIELD, None)
                yield record


def _check_decodes(fh: BinaryIO) -> None:
    """Raise ``UnicodeDecodeError`` where reading the whole file as text would: damage is never passed over."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    fh.seek(0)
    while chunk := fh.read(_SCAN_BLOCK_BYTES):
        if decoder.getstate()[0] or not chunk.isascii():
            decoder.decode(chunk)
    decoder.decode(b"", final=True)


def newest_records(runs_path: Path, limit: int) -> list[dict]:
    """``load_history(runs_path, coerce=False)[-limit:]`` for a *limit* of 1 or more, parsing only those records."""
    return [record for _, record in newest_numbered_records(runs_path, limit, number=False)]


def newest_numbered_records(runs_path: Path, limit: int, *, number: bool = True) -> list[tuple[int | None, dict]]:
    """:func:`newest_records`, each with its index in the whole history if it has no ``shard_id`` to name it.

    Finding an index means parsing every line, so the others get ``None``,
    as in :func:`newest_record`. Without *number*, all do.
    """
    records, count = _newest(runs_path, limit, count=False if number else None)
    if count is None:
        return [(None, record) for record in records]
    first = count - len(records)
    return [(None if record.get("shard_id") else first + n, record) for n, record in enumerate(records)]


def last_record_naming(
    runs_path: Path, key: str, match: Callable[[dict], bool],
) -> tuple[int | None, dict] | None:
    """The last record of ``load_history(runs_path, coerce=False)`` satisfying *match*, and its index.

    Every record that can match must hold *key* as a string value. Found from
    the end of the file, parsing only lines that hold *key*. The whole history
    is parsed when that search is unsure, and for a record with no
    ``shard_id``, which is named by its index; otherwise the index is ``None``,
    as in :func:`newest_record`.
    """
    try:
        found = find_last_record(Path(runs_path), match, key=key, sure=True)
        if found is None:
            return None
        _, record = found
        if record.get("shard_id"):
            record.pop(INTEGRITY_AS_STORED_FIELD, None)
            return None, record
    except (OSError, KeySearchUnsureError):
        pass
    matching = ((i, r) for i, r in enumerate(load_history(runs_path, coerce=False)) if match(r))
    return max(matching, key=lambda each: each[0], default=None)


def last_record_with_id(runs_path: Path, ref: str) -> tuple[int | None, dict] | None:
    """The newest record whose receipt_id, shard_id or run_id is *ref* (see :func:`last_record_naming`)."""
    return last_record_naming(
        runs_path, ref, lambda r: ref in (r.get("receipt_id"), r.get("shard_id"), r.get("run_id")))


def history_holding(runs_path: Path, key: str, *, coerce: bool = True) -> list[dict]:
    """The records of ``load_history(runs_path, coerce=coerce)`` that hold *key* as a string value, or all of them.

    For a reader that then picks its records by one stored id: every record
    with that id is here, in order, without the rest being parsed. The whole
    history is returned when that search is unsure, and when a record found
    has no ``shard_id``, because such a record is named by its position in it.
    """
    runs_path = Path(runs_path)
    try:
        found = find_records_holding(runs_path, key)
    except (OSError, KeySearchUnsureError):
        return load_history(runs_path, coerce=coerce)
    if not all(record.get("shard_id") for record in found):
        return load_history(runs_path, coerce=coerce)
    for record in found:
        record.pop(INTEGRITY_AS_STORED_FIELD, None)
    return [coerced_record(record) for record in found] if coerce else found


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


SEALED_AT_FIELD = "sealed_at"


class SealedReceiptError(ValueError):
    """The latest record is a sealed Receipt, which is never amended in place.

    Historical imports (``openshard/ingest/``) are written once with
    ``sealed_at``; later evidence goes to append-only attachments instead.
    """


def amend_latest_record(
    runs_path: Path,
    kind: str,
    mutate: Callable[[dict], None],
    *,
    source: str = "cli",
) -> dict | None:
    """Apply *mutate* to the latest stored record under the history lock.

    *kind* names what is being amended (``"note"``, ``"developer_feedback"``)
    and is recorded in the additive ``amendments`` list. *mutate* receives a
    deep copy of the persisted record and edits it in place; it must only add
    or replace the metadata it owns.

    Returns the record exactly as written, or ``None`` when there is no record
    to amend (nothing is written and no directory is created in that case).
    Raises :class:`SealedReceiptError` (nothing written) when the latest
    record is sealed.
    See the module docstring for the integrity contract.
    """
    runs_path = Path(runs_path)

    def _transform(stored: dict) -> dict:
        if stored.get(SEALED_AT_FIELD):
            raise SealedReceiptError("the latest receipt is sealed and cannot be amended")
        before = verify_shard_hash(stored)
        record = copy.deepcopy(stored)
        mutate(record)

        existing = record.get(AMENDMENTS_FIELD)
        amendments = (
            list(existing)
            if isinstance(existing, list) and all(isinstance(a, dict) for a in existing)
            else []
        )
        restamp = before["status"] == _INTEGRITY_VALID
        amendments.append({
            "schema_version": AMENDMENT_SCHEMA_VERSION,
            "kind": kind,
            "recorded_at": _utc_now_iso(),
            "source": source,
            "integrity_before": before["status"],
            "content_hash_restamped": restamp,
        })
        record[AMENDMENTS_FIELD] = amendments

        if restamp:
            record[SHARD_HASH_FIELD] = compute_shard_hash(record)
        # "missing": never stamp on amendment -- the record stays "Not recorded".
        # "mismatch": leave the stored hash alone -- the record stays "Mismatch".
        return record

    return amend_last_jsonl(runs_path, _transform)
