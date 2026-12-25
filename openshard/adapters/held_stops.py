"""Turns that ended a moment ago, waiting for the last of their tool hooks (capture service).

Codex does not wait for its ``PostToolUse`` hooks, so the last one of a turn can still be on its way when the
``Stop`` that seals the turn arrives. The service keeps such a session's queue on disk for ``STOP_HOLD_SECONDS``
and then replays it in order (``claude_queue_lines.late_tools_first``). A cloud Claude session whose usage arrives
as reports (``claude_telemetry_usage``) waits the same way for its last request. Nothing is kept in memory but the session's
key: a service that dies meanwhile replays the queue on its next start.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from openshard.adapters import claude_telemetry_usage, codex_turn
from openshard.adapters.capture_agents import AGENT_CODEX
from openshard.adapters.claude_hooks import (
    EVENT_INTERRUPT,
    EVENT_STOP,
    EVENT_USER_PROMPT_SUBMIT,
)

Key = tuple[str, str]  # repository root, session queue key
_IDLE_WAIT = 0.5


def opens_turn(agent: str, event: str) -> bool:
    """Whether the working tree must be read now, while the agent waits, as what the next turn starts from.

    Codex waits for its prompt hook. Read later, by the worker, a file the turn already wrote would look as if it
    had been there before.
    """
    return agent == AGENT_CODEX and event == EVENT_USER_PROMPT_SUBMIT


class HeldStops:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._due: dict[Key, float] = {}

    def takes(self, root: Path, session_id: str, agent: str, event: str) -> bool:
        """Whether this hook's session now waits. The next prompt ends the wait: its turn may change files at once."""
        key = (str(root), session_id)
        with self._lock:
            if agent == AGENT_CODEX and event in (EVENT_STOP, EVENT_INTERRUPT):
                self._due[key] = time.monotonic() + codex_turn.STOP_HOLD_SECONDS
                return True
            if event == EVENT_STOP and claude_telemetry_usage.reports(session_id, agent):
                self._due[key] = time.monotonic() + claude_telemetry_usage.STOP_HOLD_SECONDS
                return True
            if event == EVENT_USER_PROMPT_SUBMIT:
                self._due.pop(key, None)
        return False

    def holds(self, root: Path, session_id: str) -> bool:
        with self._lock:
            return (str(root), session_id) in self._due

    def count(self, in_flight: Callable[[], int]) -> int:
        """Held sessions plus *in_flight*, read together so one moving between the two is never missed."""
        with self._lock:
            return len(self._due) + in_flight()

    def release(self, queue: Callable[[Path, str], None], *, everything: bool) -> float:
        """*queue* every session that is due (all of them when stopping). Returns how long until the next one."""
        now = time.monotonic()
        with self._lock:
            for root, session_id in [key for key, when in self._due.items() if everything or now >= when]:
                queue(Path(root), session_id)
                del self._due[(root, session_id)]
            wait = min((when - now for when in self._due.values()), default=_IDLE_WAIT)
        return max(0.01, min(wait, _IDLE_WAIT))


__all__ = ["HeldStops", "opens_turn"]
