"""Text that every terminal can print."""
from __future__ import annotations

import locale
import sys

_ASCII_FALLBACKS: tuple[tuple[str, str], ...] = (
    ("→", "->"),   # →
    ("–", "-"),    # –
    ("—", "-"),    # —
    ("✓", "OK"),   # ✓
    ("✔", "OK"),   # ✔
    ("✖", "X"),    # ✖
    ("⚠", "!"),    # ⚠
)


def _safe_console_text(text: str) -> str:
    """Return *text* encoded safely for the current stdout.

    On UTF-8 terminals the string is returned unchanged. On narrow encodings
    (e.g. Windows CP1252) common symbols are substituted with readable ASCII
    equivalents before the final errors="replace" pass, so output stays legible
    rather than showing '?'.
    """
    encoding = getattr(sys.stdout, "encoding", None) or locale.getpreferredencoding(False) or "utf-8"
    try:
        text.encode(encoding)
        return text
    except (UnicodeEncodeError, LookupError):
        for char, replacement in _ASCII_FALLBACKS:
            text = text.replace(char, replacement)
        return text.encode(encoding, errors="replace").decode(encoding)
