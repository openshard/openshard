"""Durable append and bounded replay batches for the capture service."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from openshard.adapters.claude_hooks import _PERSISTED_APPLIED_IDS


class QueueWriter:
    """Both operations run under the capture recorder's per-session lock."""

    def __init__(self) -> None:
        self._queue_sizes: dict[Path, int] = {}

    def append(self, path: Path, queue_key: str, line: dict) -> None:
        blob = (json.dumps(line, separators=(",", ":")) + "\n").encode("utf-8")
        # A crash can replay the entire current file. Keep it within the
        # event IDs persisted by claude_hooks, even across restarts.
        size = self._queue_sizes.get(path)
        if size is None or size >= _PERSISTED_APPLIED_IDS:
            self.rotate(path, queue_key)
            size = 0
        try:
            fh = open(path, "ab")
        except FileNotFoundError:
            path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(path, "ab")
        with fh:
            fh.write(blob)
            fh.flush()
            os.fsync(fh.fileno())
        self._queue_sizes[path] = size + 1

    def rotate(self, live: Path, session_id: str) -> None:
        # Caller holds the session lock. Seal any pre-restart backlog before
        # appending so a new process cannot extend an existing replay batch.
        try:
            if live.stat().st_size:
                os.replace(live, live.with_name(f"{session_id}.queue.{time.time_ns()}.jsonl"))
            else:
                live.unlink()
        except FileNotFoundError:
            pass
        self._queue_sizes.pop(live, None)
