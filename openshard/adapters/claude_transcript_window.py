"""Where in a long Claude Code transcript a new turn's readers may start.

Every turn Receipt begins with fresh reader state, so its readers (token
usage, hook coverage, steering) used to re-read the whole session transcript
to find the few lines stamped inside the turn. They all drop a line stamped
before the Receipt began, so a prefix whose every ``timestamp`` is older than
that can be skipped without changing what they return.

This module remembers, per transcript, byte offsets (always just after a
newline), the latest ``timestamp`` found anywhere before each, and a checksum
of everything read. Nothing is skipped until that checksum matches the file's
current bytes, so a transcript that was rewritten, truncated or replaced is
read again from the start. Checking reads those bytes but parses none of them.

Memory only, no transcript content: a restarted service parses the file once
more. Whenever the answer is not certain (a stamp that cannot be compared, no
window) the offset is 0, a full read.
"""
from __future__ import annotations

import json
import math
import re
import threading
import zlib
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, NamedTuple

# Readers accept some lines stamped shortly before the window (steering: a queued prompt, 6 s).
WINDOW_MARGIN_SECONDS = 10.0
_STEP_BYTES = 256 * 1024  # distance between remembered offsets; a smaller file is simply read whole
_CHECK_BYTES = 1024 * 1024  # checksummed at a time (bounded memory)
_MAX_TRACKED = 256  # transcripts remembered, least recently used dropped first

# Every string-valued ``timestamp`` key at any depth. JSON escapes quotes inside
# strings, so transcript *text* never matches; a nested record's stamp does,
# which can only make the answer earlier.
_STAMP_RE = re.compile(rb'"timestamp"[ \t]*:[ \t]*"([^"\r\n]*)')
_USUAL_STAMP_RE = re.compile(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")
_ESCAPED_LETTER_RE = re.compile(rb"\\u00[67]")  # a key could be spelled with these: parse that line


class _Seen(NamedTuple):
    marks: tuple[tuple[int, float], ...]  # (offset, latest stamp before it), both ascending
    checksum: int  # of every byte before the last offset


_seen: OrderedDict[str, _Seen] = OrderedDict()
# Held only to look up or store an entry, never while reading a file. Entries are immutable and
# checked against the file on every use, so any thread's entry is safe for every other.
_seen_lock = threading.Lock()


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


def _checksum(fh: BinaryIO, end: int) -> int | None:
    """The checksum of the first *end* bytes; None when the file is shorter."""
    checksum = 0
    while end and (data := fh.read(min(end, _CHECK_BYTES))):
        checksum = zlib.crc32(data, checksum)
        end -= len(data)
    return None if end else checksum


def _marks(path: Path) -> tuple[tuple[int, float], ...]:
    """The marks of *path* as it is now, up to its last complete line."""
    key = str(path)
    with _seen_lock:
        known = _seen.get(key)
    with path.open("rb") as fh:
        if known is None or _checksum(fh, known.marks[-1][0]) != known.checksum:
            known = _Seen(((0, -math.inf),), 0)  # new, replaced, truncated or rewritten: start over
            fh.seek(0)
        marks, checksum = list(known.marks), known.checksum
        offset, latest = marks[-1]
        while stretch := fh.readlines(_STEP_BYTES):
            unfinished = b"" if stretch[-1].endswith(b"\n") else stretch.pop()  # still being written
            lines = b"".join(stretch)
            if lines:
                offset += len(lines)
                checksum = zlib.crc32(lines, checksum)
                newest = max(latest, _latest(lines))
                if newest == latest and len(marks) > 1:
                    marks.pop()  # nothing later in this stretch: one offset stands for both
                latest = newest
                marks.append((offset, latest))
            if unfinished:
                break
    seen = _Seen(tuple(marks), checksum)
    with _seen_lock:
        _seen[key] = seen
        _seen.move_to_end(key)
        while len(_seen) > _MAX_TRACKED:
            _seen.popitem(last=False)
    return seen.marks


def start_offset(path: Path, since: datetime | None) -> int:
    """The offset a reader of lines stamped at or after *since* may start at. 0 when not certain. Never raises."""
    if since is None:
        return 0
    try:
        if path.stat().st_size <= _STEP_BYTES:
            return 0
        bound = since.timestamp() - WINDOW_MARGIN_SECONDS
        start = 0
        for offset, latest in _marks(path):
            if latest >= bound:
                break
            start = offset
        return start
    except (OSError, ValueError, OverflowError):
        return 0
