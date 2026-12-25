"""The short target recorded for a shell call: a program and, for a few known tools, its first subcommand.

``cd /repo && git commit -m "..."`` is a ``git commit`` call, not a ``cd``.
Only a leading ``cd <dir>`` and leading ``NAME=value`` assignments are
stepped over. Never an argument, a path or an assignment's value.
"""

from __future__ import annotations

import re

_PROGRAM_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,40}$")
_LEADING_CD_RE = re.compile(r"""^cd\s+(?:"[^"]*"|'[^']*'|[^\s"';&|]+)\s*(?:&&|;)\s*""")
_ASSIGNMENT_RE = re.compile(r"""^[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|'[^']*'|[^\s"';&|]*)\s+""")
# The first word after these programs is a fixed subcommand, never something a person typed as data.
_SUBCOMMANDS = {
    "git": frozenset({"add", "apply", "bisect", "blame", "branch", "checkout", "cherry-pick", "clean", "clone",
                      "commit", "diff", "fetch", "grep", "init", "log", "ls-files", "merge", "mv", "pull", "push",
                      "rebase", "reset", "restore", "revert", "rm", "show", "stash", "status", "switch", "tag",
                      "worktree"}),
    "gh": frozenset({"api", "issue", "pr", "release", "repo", "run", "workflow"}),
    "npm": frozenset({"ci", "exec", "install", "run", "test"}),
    "pnpm": frozenset({"add", "build", "exec", "install", "lint", "run", "test"}),
    "yarn": frozenset({"add", "build", "install", "lint", "run", "test"}),
    "cargo": frozenset({"build", "check", "clippy", "fmt", "run", "test"}),
    "go": frozenset({"build", "fmt", "generate", "mod", "run", "test", "vet"}),
    "docker": frozenset({"build", "compose", "exec", "ps", "pull", "push", "run"}),
    "uv": frozenset({"add", "pip", "run", "sync"}),
}


def command_target(collapsed: str) -> str | None:
    """The target of an already scrubbed, whitespace-collapsed command, or None when its first word is unsafe."""
    first = collapsed.split(" ", 1)[0] if collapsed else ""
    rest = _LEADING_CD_RE.sub("", collapsed, count=1)
    for _ in range(5):
        stepped = _ASSIGNMENT_RE.sub("", rest, count=1)
        if stepped == rest:
            break
        rest = stepped
    words = rest.split(" ", 2)
    program = words[0].rstrip(";") if words[0] else first
    if not _PROGRAM_RE.match(program):
        return None
    if len(words) > 1 and words[1].rstrip(";") in _SUBCOMMANDS.get(program, ()):
        return f"{program} {words[1].rstrip(';')}"
    return program


__all__ = ["command_target"]
