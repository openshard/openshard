"""Read a history again without parsing the records an earlier pass already read.

Every sealed turn starts a sync pass, and nearly all of the history it reads was
there last time. For each line it has seen, ``KnownRecords`` keeps a digest and
the little a pass needs to tell that the Receipt is already hosted, or may be
sent. Those lines come back as ``KnownRecord``s, which parse their line only when something
else is asked of them.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from openshard.history.receipt_identity import RECEIPT_ID_FIELD
from openshard.history.shard_hash import INTEGRITY_AS_STORED_FIELD, SHARD_HASH_FIELD
from openshard.history.store import (
    _line_key,
    _parse_record,
    _read_settled,
    coerced_record,
    history_holding,
)
from openshard.sync.envelope import settled_reason

_FIELDS = (RECEIPT_ID_FIELD, "run_id", SHARD_HASH_FIELD, INTEGRITY_AS_STORED_FIELD)


def _record(line: str) -> dict | None:
    """What ``load_history(coerce=True)`` gives for *line*, or None when it skips it."""
    parsed = _parse_record(line)
    if parsed is None:
        return None
    parsed.pop(INTEGRITY_AS_STORED_FIELD, None)
    return coerced_record(parsed)


class KnownRecord(dict):
    """A stored record that holds ``_FIELDS`` and reads the rest from its line when first asked.

    ``settled`` is what ``settled_reason`` says of the whole record.
    """

    __slots__ = ("_line", "settled")

    def __init__(self, held: dict[str, Any], line: str, settled: str | None = None) -> None:
        super().__init__(held)
        self._line: str | None = line
        self.settled = settled

    def _whole(self) -> None:
        line, self._line = self._line, None
        if line is not None:
            self.clear()  # so the fields are in their stored order
            self.update(_record(line) or {})

    def get(self, key: Any, default: Any = None) -> Any:
        if key not in _FIELDS:
            self._whole()
        return super().get(key, default)

    def __getitem__(self, key: Any) -> Any:
        if key not in _FIELDS:
            self._whole()
        return super().__getitem__(key)

    def __contains__(self, key: object) -> bool:
        if key not in _FIELDS:
            self._whole()
        return super().__contains__(key)

    def __iter__(self) -> Iterator:
        self._whole()
        return super().__iter__()

    def __len__(self) -> int:
        self._whole()
        return super().__len__()

    def __eq__(self, other: object) -> bool:
        self._whole()
        return super().__eq__(other)

    __hash__ = None  # type: ignore[assignment]

    def keys(self) -> Any:
        self._whole()
        return super().keys()

    def values(self) -> Any:
        self._whole()
        return super().values()

    def items(self) -> Any:
        self._whole()
        return super().items()

    def copy(self) -> dict:
        return dict(self.items())

    def __deepcopy__(self, memo: dict) -> dict:
        return copy.deepcopy(self.copy(), memo)


class OneReceipt:
    """Only the records that hold one ``receipt_id``, for a pass that sends that Receipt and nothing else."""

    def __init__(self, receipt_id: str) -> None:
        self._receipt_id = receipt_id

    def load(self, runs_path: Path) -> list[dict]:
        """The records of ``load_history(runs_path, coerce=True)`` that hold it, or all of them (``history_holding``)."""
        return history_holding(runs_path, self._receipt_id)


class KnownRecords:
    """The lines of one repository's history that earlier passes read."""

    def __init__(self) -> None:
        self._held: dict[bytes, tuple[dict[str, Any], str | None]] = {}

    def load(self, runs_path: Path) -> list[dict]:
        """The same records as ``load_history(runs_path, coerce=True)``."""
        previous, self._held = self._held, {}
        try:
            if not runs_path.exists():
                return []
            text = _read_settled(runs_path)
        except OSError:
            return []
        records: list[dict] = []
        for line in text.splitlines():
            digest = _line_key(line)
            held = previous.get(digest) or self._held.get(digest)
            if held is None:
                record = _record(line)
                if record is None:
                    continue
                held = {name: record[name] for name in _FIELDS if name in record}, settled_reason(record)
            self._held[digest] = held
            records.append(KnownRecord(held[0], line, held[1]))
        return records
