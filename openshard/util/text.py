"""Text that every store downstream can hold."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


def _clean(text: str) -> str:
    if "\x00" not in text:
        if text.isascii():
            return text
        try:
            text.encode("utf-8")
            return text
        except UnicodeEncodeError:
            pass
    return _UNSTORABLE.sub("\ufffd", text)


def storable_text(value: Any) -> Any:
    """*value* with each NUL and each half of a broken emoji replaced by U+FFFD.

    JSON can carry both, for example when an agent cuts a long string in the middle of an
    emoji. UTF-8 files cannot hold the second and Postgres cannot hold either, so one such
    character would otherwise cost the whole event or Receipt.
    """
    if isinstance(value, str):
        return _clean(value)
    if isinstance(value, Mapping):
        return {_clean(k) if isinstance(k, str) else k: storable_text(v) for k, v in value.items()}
    if isinstance(value, list):
        return [storable_text(v) for v in value]
    return value
