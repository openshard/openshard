"""Prompts that answer something but ask for nothing new: "Yea", "Go ahead", "A) Yes B) Yes".

A task is named by the prompt that starts it. When that prompt is only a reply,
its words say nothing about the work ("Yea" named a whole session once), so the
task stays unnamed until the next real request (adapters/task_continuation.py).

Only a text made *entirely* of these phrases is a reply. Anything else in it is
kept as a request: "Yes, fix the footer" is not one, nor is "Fix it".
"""

from __future__ import annotations

import re

# Longer than any plain reply: never worth matching.
_MAX_CHARS = 200

_PHRASES = (
    r"y", r"yes", r"yea+h?", r"yep", r"yup", r"ya", r"aye", r"n", r"no", r"nope", r"nah", r"not? (?:yet|now)",
    r"ok(?:ay)?", r"k", r"sure(?: thing)?", r"of course", r"absolutely", r"definitely", r"exactly", r"agreed?", r"i agree",
    r"correct", r"right", r"true", r"approved?", r"confirm(?:ed)?", r"fine(?: by me)?", r"deal", r"done", r"understood",
    r"got it", r"makes sense", r"go(?: ahead| on| for it)?", r"proceed", r"continue", r"carry on", r"keep going", r"resume",
    r"do (?:it|that|this|so|both|all(?: of (?:it|them))?)", r"to (?:both|all)", r"both", r"all of them",
    r"(?:much |way |a lot |even )?better", r"(?:that's |thats |it's |its |looks |sounds |very |really |so |all )?(?:good|great|perfect|nice|cool|fine)",
    r"love (?:it|this|that)", r"i (?:love|like) (?:it|this|that)", r"awesome", r"amazing", r"excellent", r"brilliant", r"lgtm",
    r"thanks?(?: you)?(?: so much| a lot)?", r"ty", r"cheers", r"please", r"pls", r"then", r"now", r"and", r"hi", r"hey", r"hello",
)
# "A)", "2.", "JJ -", "L, P and Q -": which question is being answered. Never enough on its own.
_LABEL = r"(?:[a-z]{1,2}|\d{1,2})"
_LABELS = rf"{_LABEL}(?:\s*(?:,|&|and)\s*{_LABEL})*\s*[).:=-]+"
_GAP = r"[\s,.!?;:~*_)(-]*"
_RE_REPLY = re.compile(rf"{_GAP}(?:(?:{_LABELS}{_GAP})?(?:{'|'.join(_PHRASES)})(?![\w']){_GAP})+", re.I)

# What Claude's app sends when a person presses a button on a decision card.
_RE_CARD_PRESS = re.compile(
    r"\s*(?:[^\s\"“]+\s+){0,3}chose [\"“][^\n]*?[\"”] on (?:(?:the|a|your) )?decision card\b[^\n]*\s*", re.I)
_RE_SYMBOLS = re.compile(r"[^\w\s,.!?;:~*)(&='’-]+")


def is_short_reply(text: str) -> bool:
    """Whether *text* only answers something: a plain reply, or a button pressed on a decision card."""
    if _RE_CARD_PRESS.fullmatch(text):
        return True
    if len(text) > _MAX_CHARS:
        return False
    words = _RE_SYMBOLS.sub(" ", text.replace("’", "'"))
    return bool(words.strip()) and _RE_REPLY.fullmatch(words) is not None


__all__ = ["is_short_reply"]
