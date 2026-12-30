"""Enforcing policy gate for OpenShard-controlled file mutations (v1).

Flow per file: proposal -> policy evaluation -> allow / ask / deny ->
approval evidence (ask only) -> execution effect. Allowed != executed and
executed != verified: this module never claims verification.
"""
from __future__ import annotations

import fnmatch
from pathlib import PurePosixPath

from openshard.policy.decision import (
    PolicyDecision,
    make_allow,
    make_ask,
    make_deny,
)

ACTION_FILE_WRITE = "file_write"
SOURCE = "file_mutation_policy"
# Never written by OpenShard on the agent's behalf.
_DENY_PATTERNS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_ed25519",
    ".openshard/*", ".git/*",
)
# Written only with explicit approval.
_ASK_PATTERNS = (
    ".github/*", "Dockerfile", "Dockerfile.*", "docker-compose*.yml",
    "docker-compose*.yaml", "pyproject.toml", "package.json",
)

def _matches(rel: str, patterns: tuple[str, ...]) -> bool:
    # Case-fold: Windows/macOS filesystems are case-insensitive (.ENV == .env).
    # Strip trailing dots/spaces per component: Win32 normalises ".env " to ".env".
    parts = [c.rstrip(" .") for c in rel.replace("\\", "/").lower().split("/")]
    p = PurePosixPath("/".join(parts))
    text = str(p)
    return any(
        fnmatch.fnmatchcase(text, pat.lower()) or fnmatch.fnmatchcase(p.name, pat.lower())
        for pat in patterns
    )


def evaluate_file_write(
    rel: str,
    *,
    blocked_patterns: tuple[str, ...] = (),
    approval_patterns: tuple[str, ...] = (),
    builtin: bool = True,
) -> PolicyDecision:
    """Evaluate a proposed write to *rel* (repo-relative). Pure; no I/O.

    Organisation patterns can only tighten the built-in policy. A built-in
    deny always wins, then organisation denies, then either source may require
    approval. ``builtin=False`` applies the organisation's patterns alone
    (another agent's writes, ``policy/agent_gate.py``).
    """
    if builtin and ":" in rel:  # NTFS alternate data streams / drive-relative forms
        return make_deny(
            ACTION_FILE_WRITE, rel, "path contains ':' (alternate stream or drive form)",
            source=SOURCE, severity="high",
        )
    if builtin and _matches(rel, _DENY_PATTERNS):
        return make_deny(
            ACTION_FILE_WRITE, rel, "protected path (secrets/VCS/OpenShard state)",
            source=SOURCE, severity="high",
        )
    if blocked_patterns and _matches(rel, blocked_patterns):
        return make_deny(
            ACTION_FILE_WRITE, rel, "blocked by organisation write-path policy",
            source="organisation_policy", severity="high",
        )
    if builtin and _matches(rel, _ASK_PATTERNS):
        return make_ask(ACTION_FILE_WRITE, rel, "sensitive path requires approval", source=SOURCE)
    if approval_patterns and _matches(rel, approval_patterns):
        return make_ask(
            ACTION_FILE_WRITE, rel, "organisation policy requires approval for this path",
            source="organisation_policy",
        )
    return make_allow(ACTION_FILE_WRITE, rel, "ordinary path", source=SOURCE)
