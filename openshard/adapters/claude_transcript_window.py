"""Where in a long Claude Code transcript a new turn's readers may start.

Every turn Receipt begins with fresh reader state, so its readers (token
usage, hook coverage, steering) used to re-read the whole session transcript
to find the few lines stamped inside the turn. They all drop a line stamped
before the Receipt began, so leading lines whose every ``timestamp`` is older
than that can be skipped without changing what they return.

This module remembers one such prefix per transcript: its length, the latest
``timestamp`` in it and its checksum. It is skipped only when the checksum
matches the bytes of the reader's own open file, so a transcript that was
rewritten, truncated or replaced is read again from the start.

Memory only, no transcript content. Whenever the answer is not certain the
offset is 0: a full read.
"""
from __future__ import annotations

import math
import os
import re
import threading
import zlib
from collections import OrderedDict
from datetime import datetime
from typing import BinaryIO, NamedTuple

# Readers accept some lines stamped shortly before the window (steering: a queued prompt, 6 s).
WINDOW_MARGIN_SECONDS = 10.0
_STEP_BYTES = 256 * 1024  # searched for timestamps at a time; a smaller file is simply read whole
_MAX_LINE_BYTES = 8 * 1024 * 1024  # a line longer than this ends the prefix: finding its stamp costs a read of it
_CHECK_BYTES = 1024 * 1024  # checksummed at a time (bounded memory)
_MAX_TRACKED = 256  # transcripts remembered, least recently used dropped first

# Every string-valued ``timestamp`` key at any depth. JSON escapes quotes inside
# strings, so transcript *text* never matches; a nested record's stamp does,
# which can only make the prefix shorter.
_STAMP_RE = re.compile(rb'"timestamp"[ \t]*:[ \t]*"([^"\r\n]*)')
_ESCAPED_KEY_RE = re.compile(rb'"[a-z]*\\u00[67]')  # "time\u0073tamp": legal JSON that nothing writes


class _Prefix(NamedTuple):
    end: int  # always just after a newline
    latest: float  # the latest stamp before it
    checksum: int  # of every byte before it


_NOTHING = _Prefix(0, -math.inf, 0)
_known: OrderedDict[str, _Prefix] = OrderedDict()
# Held only to look up or store an entry, never while reading a file. Entries are immutable and
# checked against the file on every use, so any thread's entry is safe for every other.
_known_lock = threading.Lock()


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


def _latest(lines: bytes) -> float:
    """The latest ``timestamp`` in *lines*, never earlier than any a reader would see."""
    if _ESCAPED_KEY_RE.search(lines):
        return math.inf
    return max(map(_epoch, set(_STAMP_RE.findall(lines))), default=-math.inf)


def _matches(stream: BinaryIO, prefix: _Prefix) -> bool:
    """Whether *stream*, at its start, still begins with *prefix*. Leaves it just after."""
    left, checksum = prefix.end, 0
    while left and (data := stream.read(min(left, _CHECK_BYTES))):
        checksum = zlib.crc32(data, checksum)
        left -= len(data)
    return not left and checksum == prefix.checksum


def start_offset(stream: BinaryIO, since: datetime | None) -> int:
    """Where a reader of lines stamped at or after *since* may start in *stream*, an open transcript.

    0 when not certain. Moves *stream*: seek before reading. Reading on from the
    same open file is what makes the answer hold when the path is replaced.
    """
    if since is None:
        return 0
    try:
        if os.fstat(stream.fileno()).st_size <= _STEP_BYTES:
            return 0
        bound = since.timestamp() - WINDOW_MARGIN_SECONDS
        key = str(stream.name)
        with _known_lock:
            prefix = _known.get(key, _NOTHING)
        if prefix.latest >= bound:
            return 0  # an earlier window than the last one asked for
        stream.seek(0)
        if not _matches(stream, prefix):
            prefix = _NOTHING  # replaced, truncated or rewritten: start over
            stream.seek(0)
        # Stops at the first lines that may be inside the window: those are only read by the reader itself.
        while data := stream.read(_STEP_BYTES) + stream.readline(_MAX_LINE_BYTES):
            lines = data[: data.rfind(b"\n") + 1]
            if not lines or (latest := _latest(lines)) >= bound:
                break
            prefix = _Prefix(prefix.end + len(lines), max(prefix.latest, latest), zlib.crc32(lines, prefix.checksum))
            if len(lines) != len(data):
                break  # still being written, or too long
        with _known_lock:
            _known[key] = prefix
            _known.move_to_end(key)
            while len(_known) > _MAX_TRACKED:
                _known.popitem(last=False)
        return prefix.end
    except (OSError, ValueError, OverflowError):
        return 0
