"""Put text the app did not write (user input, command output, recorded names) into markup safely."""

from __future__ import annotations

from importlib.util import find_spec

from rich.markup import escape as _escape_rich

# Textual before 2.0 parses Rich markup, whose own escape is right for it.
_TEXTUAL_PARSES_MARKUP = find_spec("textual.markup") is not None


def escape_markup(text: str) -> str:
    """Escape ``text`` so it is shown exactly as given.

    Not ``textual.markup.escape``: that one doubles backslashes the parser never folds
    back, and leaves some brackets it does parse (``[$x]``, ``[A]``) alone.
    """
    return text.replace("[", "\\[") if _TEXTUAL_PARSES_MARKUP else _escape_rich(text)


def styled(style: str, text: str) -> str:
    """``text``, escaped, inside a ``style`` tag."""
    escaped = escape_markup(text)
    if text.endswith("\\"):
        # A backslash would escape the closing tag, and markup has no way to write one there.
        return escaped
    return f"[{style}]{escaped}[/{style}]"
