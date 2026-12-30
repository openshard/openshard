"""A project's own test runner: ``./tests/runtests.py``, ``bin/test``, ``bash run-tests.sh``.

It has no standard name, so it is known by the names projects give it. Reading
one as "some other command" meant a change checked by it was never asked
whether the original tests still pass (``original_tests``). Pure; never raises.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePosixPath

_SHELLS = frozenset({"bash", "sh", "zsh", "ruby", "node", "perl", "php"})
_NAMES = frozenset({"test", "tests", "runtest", "runtests", "testrunner", "testall", "alltests", "runalltests"})
_SUFFIXES = frozenset({"", ".py", ".sh", ".bash", ".rb", ".js", ".mjs", ".ts", ".pl", ".php", ".bat", ".cmd", ".ps1"})


def _script_at(argv: list[str]) -> int:
    """Where the script *argv* runs is: the program itself, or the first word after an interpreter."""
    program = PurePosixPath(argv[0].replace("\\", "/")).name.lower() if argv else ""
    return 1 if program in _SHELLS or program.startswith(("python", "pypy")) or program in ("py", "py.exe") else 0


def is_own_runner(argv: list[str]) -> bool:
    """Whether *argv* runs a script of the project named for running its tests."""
    at = _script_at(argv)
    if len(argv) <= at or argv[at].startswith("-"):
        return False
    script = argv[at].replace("\\", "/")
    if at == 0 and "/" not in script:
        return False  # ``test`` alone is a shell command, and a bare name is not this project's script
    path = PurePosixPath(script)
    return path.suffix.lower() in _SUFFIXES and path.stem.lower().replace("-", "").replace("_", "") in _NAMES


def _names(word: str, path: str) -> bool:
    """Whether *word* names *path* or a folder of it: as a path, or as the dotted label some runners take."""
    plain = word.replace("\\", "/").split("::", 1)[0].removeprefix("./").strip("/")
    full = f"/{path}/"
    return any(f"/{form}/" in full or f"/{form}.py/" in full for form in {plain, plain.replace(".", "/")} if form)


def without_new_files(argv: list[str], existed: Iterable[str], added: list[str]) -> list[str] | None:
    """*argv* without the test files the change added, which are gone once the originals are back.

    ``None`` when it named only those: run with no names, a runner would run
    everything, or nothing.
    """
    words = [(i, w) for i, w in enumerate(argv) if i > _script_at(argv) and not w.startswith("-")]
    new = {i for i, w in words if any(_names(w, p) for p in added)}
    if not new:
        return argv
    before = list(existed)
    gone = {i for i in new if not any(_names(argv[i], p) for p in before)}
    if not gone:
        return argv
    kept = any(i not in gone and any(_names(w, p) for p in before) for i, w in words)
    return [w for i, w in enumerate(argv) if i not in gone] if kept else None


__all__ = ["is_own_runner", "without_new_files"]
