"""What sealing many Receipts in a row reads, read once for all of them.

``receipt_signing.seal_for_sync`` finds each Receipt's record, seals and later
checks by searching three whole files. A sync with a backlog does that for
every Receipt it sends, so each one cost more the longer the history was. One
``SealBatch`` per flush remembers where things are instead.

It never decides anything. Each use compares the file with the one it read
(inode, size, modification time) and reads again when they differ; for the
history and the checks, a file written in the last ``SETTLED_SECONDS`` is not
remembered at all. Whatever it is not sure of it answers with None, and the
caller searches as it does without one.
"""

from __future__ import annotations

import json
import os
import re
import string
import time
from pathlib import Path

from openshard.history import receipt_signing as rs
from openshard.history.brief_records import SETTLED_SECONDS, file_fingerprint
from openshard.history.jsonl_store import plain_record, spells_with_escape

# Fewer Receipts than this are quicker to search for one by one.
MIN_RECEIPTS = 4

_QUOTED_RECEIPT_ID = re.compile(rb'"(rcpt_[0-9a-f]{32})"')
_ID_CHARACTERS = string.ascii_letters + string.digits + "_-"


class SealBatch:
    """The records, seals and later checks of one ``.openshard`` directory, for one caller."""

    def __init__(self, history_dir: Path) -> None:
        self._dir = Path(history_dir)
        self._records: tuple[tuple, dict[str, list[tuple[int, int]]]] | None = None
        self._seals: tuple[tuple[int, int, int] | None, dict[str, list[dict]]] | None = None
        self._checks: tuple[tuple | None, object] | None = None

    # -- history -------------------------------------------------------------

    def record(self, receipt_id: str) -> dict | None:
        """The last stored record of *receipt_id*, when it is the one ``load_history`` would give."""
        from openshard.history.jsonl_store import history_file_lock

        path = self._dir / "runs.jsonl"
        try:
            with history_file_lock(path, timeout=1.0):
                now = file_fingerprint(path)
                if now is None or not _settled(now):
                    return None
                if self._records is None or self._records[0] != now:
                    self._records = (now, _record_lines(path))
                with path.open("rb") as fh:
                    for offset, size in reversed(self._records[1].get(receipt_id, [])):
                        fh.seek(offset)
                        entry = plain_record(fh.read(size))
                        if entry is None:
                            return None
                        if rs.stored_receipt_id(entry) == receipt_id:
                            return entry
        except OSError:  # LockTimeoutError too
            pass
        return None

    # -- seals (the caller holds the sidecar lock) ---------------------------

    def seal_lines(self, receipt_id: str) -> list[dict]:
        """The sidecar lines about *receipt_id*, oldest first."""
        now = file_fingerprint(rs.sidecar_path(self._dir))
        if self._seals is None or self._seals[0] != now:
            lines: dict[str, list[dict]] = {}
            for line in rs.read_sidecar(self._dir):
                named = rs._line_receipt_id(line)
                if named is not None:
                    lines.setdefault(named, []).append(line)
            self._seals = (now, lines)
        return list(self._seals[1].get(receipt_id, []))

    def sealed(self, receipt_id: str, envelope: dict) -> None:
        """Note the seal the caller just appended, unless the file grew by anything else."""
        before, lines = self._seals or (None, {})
        if before is None:
            return
        now = file_fingerprint(rs.sidecar_path(self._dir))
        written = rs.sidecar_line(envelope)
        grown = len(written) - 1 + len(os.linesep)  # ASCII, appended in text mode
        if now is not None and now[:2] == (before[0], before[1] + grown):
            lines.setdefault(receipt_id, []).append(json.loads(written))
            self._seals = (now, lines)

    # -- later checks --------------------------------------------------------

    def attestations(self, entry: dict) -> list[dict]:
        """The attestations that may name *entry*."""
        from openshard.verification.post_session import (
            ATTESTATIONS_FILENAME,
            AttestationIndex,
            load_attestations,
        )

        now = file_fingerprint(self._dir / ATTESTATIONS_FILENAME)
        if now is not None and not _settled(now):
            return load_attestations(self._dir, entry)
        if self._checks is None or self._checks[0] != now:
            self._checks = (now, AttestationIndex(load_attestations(self._dir)))
        index = self._checks[1]
        assert isinstance(index, AttestationIndex)
        return index.naming(entry)


def _settled(fingerprint: tuple[int, int, int]) -> bool:
    return fingerprint[2] / 1e9 < time.time() - SETTLED_SECONDS


def _record_lines(path: Path) -> dict[str, list[tuple[int, int]]]:
    """Receipt id -> ``(offset, size)`` of each line holding it, or nothing when a
    line could hold an id this search does not see."""
    lines: dict[str, list[tuple[int, int]]] = {}
    escape = spells_with_escape(_ID_CHARACTERS)
    offset = 0
    with path.open("rb") as fh:
        for raw in fh:
            if not raw.isascii() or escape.search(raw):
                return {}
            for named in set(_QUOTED_RECEIPT_ID.findall(raw)):
                lines.setdefault(named.decode("ascii"), []).append((offset, len(raw)))
            offset += len(raw)
    return lines


def batch_for(history_dir: Path, receipts: int) -> SealBatch | None:
    """A batch for a caller about to seal *receipts* Receipts, when one saves reading."""
    return SealBatch(history_dir) if receipts >= MIN_RECEIPTS else None


__all__ = ["MIN_RECEIPTS", "SealBatch", "batch_for"]
