"""How much of a captured shell command is read, and what a longer one leaves unknown.

Agents write whole files with a heredoc and end the same command with
``git commit`` or ``pytest``. So commits, checks and the safety class are read
from the whole command, and only then is the stored excerpt shortened
(``claude_hooks.reduce_hook_payload``). Nothing here is stored but booleans.

A command over ``MAX_COMMAND_CHARS``, or with too much text outside its heredocs
to parse, is read only in part. What the rest did is unknown: its checks get no
outcome, and the Receipt says evidence is missing.
"""

from __future__ import annotations

import re

from openshard.history.capture_completeness import REASON_INTEGRATION_LIMITATION, make_reason
from openshard.verification.check_command import UNATTRIBUTED_NOT_LAST, is_read_in_full

MAX_COMMAND_CHARS = 131_072  # Linux runs no single argument longer than this

UNREAD_DETAIL = "a command was too long to read in full; commits and checks at its end may be missing"

# A shell command that can create commits (the agent's own tool call is the
# corroboration a session-created commit needs): git, then one of these before
# the simple command ends.
_GIT_RE = re.compile(r"\bgit\b")
_COMMIT_VERB_RE = re.compile(r"\b(?:commit|cherry-pick|revert|merge|pull|am)\b")
_COMMAND_END_RE = re.compile(r"[|;&]")


def read_command(command: str | None) -> tuple[str | None, bool]:
    """The part of *command* that is read, and whether anything was left unread."""
    if command is None:
        return None, False
    read = command[:MAX_COMMAND_CHARS]
    return read, len(read) < len(command) or not is_read_in_full(read)


def writes_git(command: str | None) -> bool:
    """Whether *command* can create commits. Takes time in line with its length."""
    for part in _COMMAND_END_RE.split(command or ""):
        git = _GIT_RE.search(part)
        if git is not None and _COMMIT_VERB_RE.search(part, git.end()):
            return True
    return False


def without_outcomes(checks: list[dict]) -> list[dict]:
    """*checks* of a command whose end was not read: what ran after them, and so their outcome, is unknown."""
    kept = [{k: v for k, v in item.items() if k not in ("summary_outcome", "echoed_exit")} for item in checks]
    return [{**item, "unattributed": UNATTRIBUTED_NOT_LAST} for item in kept]


def note_unread(buf: dict, unread: bool) -> None:
    """Record on the session, once, that part of a command was not read."""
    losses = [r for r in (buf.get("capture_losses") or []) if isinstance(r, dict)]
    if unread and not any(r.get("detail") == UNREAD_DETAIL for r in losses):
        buf["capture_losses"] = [*losses, make_reason(REASON_INTEGRATION_LIMITATION, detail=UNREAD_DETAIL)]
