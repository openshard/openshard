"""One Receipt the Platform cannot store must not hold back the others.

A 500 means the Platform answered but failed on what it was sent. That is
either this one item or the Platform itself, and the rest of the pass tells
which: if anything else gets through, only the failing item waits (longer each
time); if nothing does, or several fail in a row, the whole link backs off as
it does for any outage.

The waits live in this process. A restart, or ``openshard sync now``, tries again.
"""

from __future__ import annotations

import time

from openshard.sync.config import PlatformLink
from openshard.sync.transport import SendResult

# This many server errors in a row is an outage, not a bad item.
MAX_IN_A_ROW = 3
_WAIT_MIN_SECONDS = 300.0
_WAIT_MAX_SECONDS = 3600.0

# (endpoint, organisation, kind, receipt id) -> (failures, wait until).
_HELD: dict[tuple[str, str, str, str], tuple[int, float]] = {}


class ServerErrors:
    """The server errors of one kind of send ("receipt", "evidence", "usage") in one pass."""

    def __init__(self, link: PlatformLink, kind: str, now: float | None) -> None:
        self._link = link
        self._kind = kind
        self._now = now if now is not None else time.time()
        self._in_a_row = 0
        self._answered = False
        self._failed: list[tuple[str, str, str, str]] = []

    def _key(self, receipt_id: str) -> tuple[str, str, str, str]:
        return (self._link.endpoint, self._link.organisation_id, self._kind, receipt_id)

    def waiting(self, receipt_id: str) -> bool:
        held = _HELD.get(self._key(receipt_id))
        return held is not None and self._now < held[1]

    def answered(self, receipt_id: str) -> None:
        """The Platform decided on an item: it is up."""
        _HELD.pop(self._key(receipt_id), None)
        self._answered = True
        self._in_a_row = 0

    def carry_on(self, receipt_id: str, result: SendResult) -> bool:
        """Note a failed send. False when it looks like an outage, so the pass must stop."""
        if result.status != 500:
            return False
        key = self._key(receipt_id)
        if key in _HELD:  # already known to be this item, not the Platform
            self._hold(key)
            return True
        self._in_a_row += 1
        self._failed.append(key)
        return self._in_a_row < MAX_IN_A_ROW

    def finish(self) -> bool:
        """End the pass. False when the Platform failed everything it was newly sent."""
        if self._failed and not self._answered:
            return False
        for key in self._failed:
            self._hold(key)
        return True

    def _hold(self, key: tuple[str, str, str, str]) -> None:
        failures = _HELD.get(key, (0, 0.0))[0] + 1
        wait = min(_WAIT_MIN_SECONDS * 2 ** min(failures - 1, 10), _WAIT_MAX_SECONDS)
        _HELD[key] = (failures, self._now + wait)
