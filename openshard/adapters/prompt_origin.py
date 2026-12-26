"""Who wrote a prompt: a person, or another agent passing on work of its own.

A Claude project thread is also prompted by other Claude sessions: a
coordinator's or another thread's ``<relay>``, or a ``<cross-session-message>``.
Claude Code fires ``UserPromptSubmit`` for those as it does for anything a
person typed, so they were counted as the person stepping in.

T3 Code does the same between its threads, and says so in the prompt's first line.

Only a prompt that *opens* with such a frame and carries no person's message is
called an agent's. Everything else returns None: not shown to be an agent's.
That includes a scheduled or scripted prompt. T3 Code marks those too, but its
line does not say whether a person or an agent set them up.
Nothing here stores the prompt.
"""

from __future__ import annotations

import re

from openshard.history.task_title import split_t3_sender_line

ORIGIN_AGENT = "agent"

_RE_FRAME = re.compile(r"<(?:relay\s+from=\"|cross-session-message\s)")
# What the harness puts before the frame; its explanation may itself name the frame's tags.
_RE_WRAPPER = re.compile(
    r"<system-note>.*?</system-note>|\[MESSAGE FROM NON-USER SOURCE - NOT USER INPUT\]"
    r"|</?(?:system-reminder|wake|project|thread|coordinator-relay)\b[^>]*>", re.S)
_EXPLAINED = re.compile(r"A message from (?:this project.s coordinator session|another thread of this project)\b")
# The person's own words, copied into the frame: the prompt then carries what a person asked.
_RE_PERSON = re.compile(r"<cited\b[^>]*\sauthor=\"user\"|<message\b[^>]*\sfrom=\"human\"")
# T3 Code joins messages it could not deliver one by one, and heads a person's after an agent's with this.
_RE_T3_PERSON = re.compile(r"\n\s*\nUser message:\r?\n")


def prompt_origin(prompt: object) -> str | None:
    """``agent`` when another agent wrote the whole prompt, else None."""
    if not isinstance(prompt, str):
        return None
    t3_agent, said = split_t3_sender_line(prompt)
    if t3_agent:
        return None if _RE_T3_PERSON.search(said) else ORIGIN_AGENT
    frame = _RE_FRAME.search(prompt)
    if frame is None:
        return None
    before = _RE_WRAPPER.sub("", prompt[: frame.start()]).strip()
    if before and _EXPLAINED.match(before) is None:
        return None
    return None if _RE_PERSON.search(prompt, frame.start()) else ORIGIN_AGENT


__all__ = ["ORIGIN_AGENT", "prompt_origin"]
