"""The path/secret check every free-text Receipt value passes.

``re`` only: the command-hook client reaches this module on every hook, so it
must not pull in the Receipt projections (``history/receipt_evidence``).
"""

from __future__ import annotations

import re

# The Platform rejects a whole receipt when any string leaf looks like an
# absolute path or a secret, so a free-text value that does is dropped here
# (that one field becomes ``None``; the rest of its block is kept).
_SECRET_PATTERNS = tuple(
    re.compile(p, flags)
    for p, flags in (
        (r"sk-[A-Za-z0-9_-]{8,}", 0),
        (r"AKIA[0-9A-Z]{8,}", 0),
        (r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}", 0),
        (r"github_pat_[A-Za-z0-9_]{20,}", 0),
        (r"xox[abpr]-[A-Za-z0-9-]{10,}", 0),
        (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", 0),
        (r"\b(?:api[_-]?key|token|secret|password)\s*[=:]\s*\S+", re.IGNORECASE),
        (r"\bbearer\s+\S+", re.IGNORECASE),
    )
)
_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[/\\]")


def unsafe_text(value: str) -> bool:
    """True when *value* looks like an absolute path or carries a secret-shaped token."""
    v = value.strip()
    if v.startswith(("/", "\\")) or v.lower().startswith("file://") or _DRIVE_PATH_RE.match(v):
        return True
    return any(p.search(v) for p in _SECRET_PATTERNS)
