"""Where in a long Claude Code transcript a new turn's readers may start.

Every turn Receipt begins with fresh reader state, so its readers (token
usage, hook coverage, steering) used to re-read the whole session transcript
to find the few lines stamped inside the turn. They all drop a line stamped
before the Receipt began, so a prefix whose every ``timestamp`` is older than
that can be skipped without changing what they return.

This module remembers, per transcript, byte offsets (always just after a
newline) and the latest ``timestamp`` found anywhere before each. It reads
each byte once per process. Only offsets, times and two short hashes are kept,
in memory only: a restarted service reads the file once more. Whenever the
answer is not certain (another or a rewritten file, a stamp that cannot be
compared, no window) the offset is 0, a full read.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

# Readers accept some lines stamped shortly before the window (steering: a queued prompt, 6 s).
WINDOW_MARGIN_SECONDS = 10.0
_STEP_BYTES = 256 * 1024  # distance between remembered offsets; a smaller file is simply read whole
_CHECK_BYTES = 512  # hashed at the start of the file and just before the last offset
_MAX_TRACKED = 256  # transcripts remembered, least recently used dropped first

# Every string-valued ``timestamp`` key at any depth. JSON escapes quotes inside
# strings, so transcript *text* never matches; a nested record's stamp does,
# which can only make the answer earlier.
_STAMP_RE = re.compile(rb'"timestamp"[ \t]*:[ \t]*"([^"\r\n]*)')
_USUAL_STAMP_RE = re.compile(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")
_ESCAPED_LETTER_RE = re.compile(rb"\\u00[67]")  # a key could be spelled with these: parse that line


class _Seen(NamedTuple):
    file_id: tuple[int, int]
    head: str
    tail: str  # hash of the bytes just before ``marks[-1]``'s offset
    marks: tuple[tuple[int, float], ...]  # (offset, latest stamp before it), both ascending


# Folds of different sessions share this without a lock: entries are immutable and checked against
# the file on every use, so a lost update or an eviction only costs another read.
_seen: OrderedDict[str, _Seen] = OrderedDict()


def _epoch(stamp: bytes) -> float:
    """*stamp* as epoch seconds; ``-inf`` when no reader accepts it, ``inf`` when that is not certain."""
    from openshard.adapters.claude_transcript_usage import _parse_utc

    if b"\\" in stamp:
        return math.inf
    try:
        at = _parse_utc(stamp.decode("utf-8"))
        return at.timestamp() if at is not None else -math.inf
    except (ValueError, OverflowError):
        return math.inf


def _latest(chunk: bytes) -> float:
    """The latest ``timestamp`` in *chunk* (whole lines), never earlier than any a reader would see."""
    stamps = set(_STAMP_RE.findall(chunk))
    usual = {s for s in stamps if _USUAL_STAMP_RE.fullmatch(s)}  # fixed width: they sort as text
    latest = max((_epoch(s) for s in stamps - usual), default=-math.inf)
    if usual:
        newest = _epoch(max(usual))
        latest = max(latest, newest if newest > -math.inf else math.inf)
    if _ESCAPED_LETTER_RE.search(chunk):
        for line in chunk.splitlines():
            if not _ESCAPED_LETTER_RE.search(line):
                continue
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                continue  # no reader can parse it either
            stamp = record.get("timestamp") if isinstance(record, dict) else None
            if isinstance(stamp, str):
                latest = max(latest, _epoch(stamp.encode("utf-8", "replace")))
    return latest


def _hash_at(fh: Any, start: int, end: int) -> str:
    fh.seek(start)
    return hashlib.sha256(fh.read(end - start)).hexdigest()[:16]


def _scan(path: Path) -> _Seen:
    """What is known of *path*, brought up to its last complete line."""
    key = str(path)
    known = _seen.get(key)
    with path.open("rb") as fh:
        info = os.fstat(fh.fileno())
        file_id = (info.st_dev, info.st_ino)
        if known is not None:
            end = known.marks[-1][0]
            if (known.file_id != file_id or info.st_size < end
                    or _hash_at(fh, 0, min(end, _CHECK_BYTES)) != known.head
                    or _hash_at(fh, max(0, end - _CHECK_BYTES), end) != known.tail):
                known = None  # replaced, truncated or rewritten: start over
        marks = list(known.marks) if known is not None else [(0, -math.inf)]
        offset, latest = marks[-1]
        fh.seek(offset)
        while chunk := fh.read(_STEP_BYTES):
            if not chunk.endswith(b"\n"):
                chunk += fh.readline()
            whole = chunk.rfind(b"\n") + 1
            if not whole:
                break  # one line still being written
            offset += whole
            newest = max(latest, _latest(chunk[:whole]))
            if newest == latest and len(marks) > 1:
                marks.pop()  # nothing later in this stretch: one offset stands for both
            latest = newest
            marks.append((offset, latest))
            if whole < len(chunk):
                break
        seen = _Seen(file_id, _hash_at(fh, 0, min(offset, _CHECK_BYTES)),
                     _hash_at(fh, max(0, offset - _CHECK_BYTES), offset), tuple(marks))
    _seen[key] = seen
    _seen.move_to_end(key)
    while len(_seen) > _MAX_TRACKED:
        _seen.popitem(last=False)
    return seen


def start_offset(path: Path, since: datetime | None) -> int:
    """The offset a reader of lines stamped at or after *since* may start at. 0 when not certain. Never raises."""
    if since is None:
        return 0
    try:
        if path.stat().st_size <= _STEP_BYTES:
            return 0
        bound = since.timestamp() - WINDOW_MARGIN_SECONDS
        start = 0
        for offset, latest in _scan(path).marks:
            if latest >= bound:
                break
            start = offset
        return start
    except (OSError, ValueError, OverflowError, KeyError):
        return 0
