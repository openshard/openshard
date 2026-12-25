"""Whether a file still starts with the bytes that were read from it before.

A long-lived reader that keeps what it read must notice a file that was
rewritten, truncated or replaced. Its size and times cannot prove that; a
checksum of the bytes can, at a small part of the cost of parsing them.
"""
from __future__ import annotations

import zlib
from typing import BinaryIO

_CHUNK_BYTES = 256 * 1024  # read at a time: bounded memory


def checksum_start(stream: BinaryIO, length: int | None = None) -> tuple[int, int]:
    """``(bytes read, checksum)`` of the next *length* bytes of *stream* (all when None). Leaves it just after them."""
    done = checksum = 0
    while data := stream.read(_CHUNK_BYTES if length is None else min(_CHUNK_BYTES, length - done)):
        done += len(data)
        checksum = zlib.crc32(data, checksum)
    return done, checksum


__all__ = ["checksum_start"]
