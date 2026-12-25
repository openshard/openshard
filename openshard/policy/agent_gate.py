"""Organisation rules applied to another agent's tool call, before it runs.

The same three rules OSN enforces (blocked write paths, write paths that need
approval, blocked command prefixes), read from the same organisation policy and
matched by the same code (``file_mutation``, ``command_execution``). Openshard's
built-in rules are left out: they are OSN's own defaults, not something the
organisation asked to be applied to other agents.

What this can see, and what it cannot: a file tool's path and the text of a
shell command. A command that writes a blocked path itself (``echo x > a``, a
script) is not seen as a write, and a command prefix hidden inside a script file
or an alias is not seen at all. This is a guard rail, not a sandbox.
"""

from __future__ import annotations

import os
import re
import shlex
import time
from bisect import bisect_left
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from openshard.policy.command_execution import (
    ACTION_COMMAND_EXEC,
    command_label,
    organisation_command_blocked,
)
from openshard.policy.decision import PolicyDecision, make_ask, make_deny
from openshard.policy.file_mutation import ACTION_FILE_WRITE, evaluate_file_write
from openshard.sync.policies import OrganisationPermissions

SOURCE_ORGANISATION = "organisation_policy"
FILE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
COMMAND_TOOLS = ("Bash", "PowerShell", "Monitor")
PATCH_TOOL = "apply_patch"  # Codex; its tool_input.command is the patch document

_OPERATORS = frozenset(";&|()\n")
_RE_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Read line by line, so padding can't make the check outlast the agent's time limit for a hook.
_RE_HEREDOC = re.compile(r"(?<!<)<<-?[^\S\n]*(['\"]?)(\w+)\1")  # not ``<<<``, which takes no body
_RE_PATCH_FILE = re.compile(r"^[^\S\n]*\*\*\*[^\S\n]+(?:(?:Add|Update|Delete)[^\S\n]+File|Move[^\S\n]+to):(.*)$", re.M)
_WRAPPERS = frozenset({"sudo", "env", "command", "nohup", "time", "exec", "builtin", "then", "do", "else", "!", "{"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "pwsh", "powershell"})
_MAX_DEPTH = 4
_MAX_LENGTH = 200_000  # characters, heredoc bodies left out
_MAX_PATH = 4_096  # characters; longer than a file system takes, and slow to walk
# Seconds. An agent gives the hook 10, and past that it may drop the check and run the step.
TIME_LIMIT = 4.0


class _OutOfTime(Exception):
    """The check has used its time, so a person decides instead."""


def _in_time(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise _OutOfTime


def _split(text: str, deadline: float) -> list[list[str]] | None:
    """The simple commands in *text*, or None when it cannot be read as shell words."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    commands: list[list[str]] = [[]]
    try:
        for token in lexer:
            _in_time(deadline)
            if token and set(token) <= _OPERATORS:
                commands.append([])
            else:
                commands[-1].append(token)
    except ValueError:
        return None
    return [c for c in commands if c]


def _without_heredocs(text: str, deadline: float) -> str:
    """*text* without the body and closing word of each closed heredoc. An unclosed one is left in, to be read."""
    if "<<" not in text:
        return text
    lines = text.split("\n")
    closing: dict[str, list[int]] = {}
    for number, line in enumerate(lines):
        _in_time(deadline)
        words = line.split(None, 1)
        if words:
            closing.setdefault(words[0], []).append(number)
    kept: list[str] = []
    number = 0
    while number < len(lines):
        _in_time(deadline)
        line = lines[number]
        kept.append(line)
        number += 1
        for opened in _RE_HEREDOC.finditer(line):
            ends = closing.get(opened.group(2), [])
            at = bisect_left(ends, number)
            if at == len(ends):
                continue
            kept[-1] = line[:opened.start()] + line[opened.end():]
            number = ends[at]
            lines[number] = lines[number].lstrip().removeprefix(opened.group(2))
            break
    return "\n".join(kept)


def commands_in(text: str, deadline: float, depth: int = 0) -> Iterator[list[str] | None]:
    """Every command *text* runs, wrappers and nested shells opened. None marks a part that could not be read."""
    if depth >= _MAX_DEPTH:
        yield None
        return
    plain = _without_heredocs(text, deadline)
    for inner in re.findall(r"\$\(([^()]*)\)|`([^`]*)`", plain):
        yield from commands_in(inner[0] or inner[1], deadline, depth + 1)
    found = _split(plain, deadline)
    if found is None:
        yield None
        return
    for argv in found:
        while argv and (argv[0] in _WRAPPERS or _RE_ASSIGNMENT.match(argv[0])):
            wrapper = argv.pop(0)
            while wrapper in ("sudo", "env") and argv and argv[0].startswith("-"):
                argv.pop(0)
        if not argv:
            continue
        yield argv
        if os.path.basename(argv[0]).removesuffix(".exe").lower() in _SHELLS:
            flag = next((i for i, a in enumerate(argv) if a.lower() in ("-c", "-lc", "-command")), None)
            if flag is not None and flag + 1 < len(argv):
                yield from commands_in(argv[flag + 1], deadline, depth + 1)


def _command_decision(text: str, blocked: tuple[str, ...], deadline: float) -> PolicyDecision | None:
    if not blocked:
        return None
    text = _without_heredocs(text, deadline)
    if len(text) > _MAX_LENGTH:
        return make_ask(ACTION_COMMAND_EXEC, None, "this command is too long to check against your organisation's rules",
                        source=SOURCE_ORGANISATION)
    unread = False
    seen: set[tuple[str, ...]] = set()
    for argv in commands_in(text, deadline):
        _in_time(deadline)
        if argv is None:
            unread = True
            continue
        if tuple(argv) in seen:
            continue
        seen.add(tuple(argv))
        if organisation_command_blocked(argv, blocked):
            return make_deny(ACTION_COMMAND_EXEC, command_label(argv), "blocked by organisation command policy",
                             source=SOURCE_ORGANISATION, severity="high")
    words = " ".join(text.lower().split())
    if unread and any(" ".join(p.lower().split()) in words for p in blocked):
        return make_ask(ACTION_COMMAND_EXEC, None, "this command may include one your organisation blocks",
                        source=SOURCE_ORGANISATION)
    return None


def repository_of(path: Path) -> Path | None:
    """The checkout holding *path* (``.git`` is a folder, or a file in a worktree); None outside one."""
    return next((p for p in path.parents if (p / ".git").exists()), None)


def _path_decision(raw: str, cwd: Path, rules: OrganisationPermissions) -> PolicyDecision | None:
    if len(raw) > _MAX_PATH:
        return make_ask(ACTION_FILE_WRITE, None, "this path is too long to check against your organisation's rules",
                        source=SOURCE_ORGANISATION)
    named = Path(os.path.normpath(cwd / raw))
    strictest: PolicyDecision | None = None
    for path in {named, Path(os.path.realpath(named))}:  # a link may point into a blocked folder
        root = repository_of(path)
        if root is None:
            continue
        found = evaluate_file_write(path.relative_to(root).as_posix(), blocked_patterns=rules.blocked_write_paths,
                                    approval_patterns=rules.approval_write_paths, builtin=False)
        if found.decision == "deny":
            return found
        if found.decision == "ask":
            strictest = found
    return strictest


def _patch_decision(patch: str, cwd: Path, rules: OrganisationPermissions, deadline: float) -> PolicyDecision | None:
    """The strictest rule any file in an ``apply_patch`` document meets. Reads file headers only."""
    met: list[PolicyDecision] = []
    for raw in dict.fromkeys(p for p in map(str.strip, _RE_PATCH_FILE.findall(patch)) if p):
        _in_time(deadline)
        found = _path_decision(raw, cwd, rules)
        if found is not None:
            met.append(found)
    return next((d for d in met if d.decision == "deny"), met[0] if met else None)


def evaluate_tool_call(
    tool: object, tool_input: object, cwd: Path, rules: OrganisationPermissions, deadline: float | None = None,
) -> PolicyDecision | None:
    """The organisation rule this call meets (``deny`` or ``ask``); None when no rule applies. Never an allow.

    Past *deadline* (``time.monotonic()``, by default ``TIME_LIMIT`` from now) the answer is ``ask``.
    """
    try:
        return _evaluate(tool, tool_input, cwd, rules, time.monotonic() + TIME_LIMIT if deadline is None else deadline)
    except _OutOfTime:
        return make_ask(ACTION_FILE_WRITE if tool == PATCH_TOOL else ACTION_COMMAND_EXEC, None,
                        "this step takes too long to check against your organisation's rules",
                        source=SOURCE_ORGANISATION)


def _evaluate(tool: object, tool_input: object, cwd: Path, rules: OrganisationPermissions, deadline: float) -> PolicyDecision | None:
    fields: Mapping[str, Any] = tool_input if isinstance(tool_input, Mapping) else {}
    if tool in COMMAND_TOOLS and isinstance(fields.get("command"), str):
        command = fields["command"]
        blocked = _command_decision(command, rules.blocked_command_prefixes, deadline)
        if blocked is None and "*** Begin Patch" in command:  # a patch sent through the shell
            return _patch_decision(command, cwd, rules, deadline)
        return blocked
    if tool == PATCH_TOOL and isinstance(fields.get("command"), str):
        return _patch_decision(fields["command"], cwd, rules, deadline)
    if tool in FILE_TOOLS:
        raw = fields.get("file_path") or fields.get("notebook_path")
        if isinstance(raw, str) and raw:
            return _path_decision(raw, cwd, rules)
    return None


__all__ = ["ACTION_FILE_WRITE", "COMMAND_TOOLS", "FILE_TOOLS", "PATCH_TOOL", "TIME_LIMIT", "commands_in", "evaluate_tool_call", "repository_of"]
