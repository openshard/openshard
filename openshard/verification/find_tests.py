"""Find a project's tests when nothing configures them, and notice when there are none.

Most small projects have tests but no pytest configuration, and most new ones
have configuration but no tests. Both used to produce a misleading Receipt:
the first was never re-run ("no approved check to run"), the second was
re-run and recorded as *failed*, because ``pytest`` exits 5 when it finds
nothing and npm's placeholder ``test`` script always exits 1.

Everything here reads file names, plus the text of the test files a change
selects. It never runs anything, and it only ever leads to the standard
runners (pytest, unittest, a package script named for checks): a script with
an unfamiliar name is never guessed at.
"""

from __future__ import annotations

import configparser
import os
import re
import tomllib
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath

from openshard.analysis.repo import is_placeholder

_SKIP_PARTS = frozenset({
    "node_modules", ".git", ".openshard", "dist", "build", ".venv", "venv", "env", "site-packages", ".tox", "__pycache__",
})
_MAX_WALKED = 20_000
_IMPORTS_UNITTEST = re.compile(r"^\s*(?:import unittest\b|from unittest\b)", re.MULTILINE)
_NAMES_PYTEST = re.compile(r"\bpytest\b")
# A project that says where or how its tests are named may hold tests these names miss.
_CUSTOM_DISCOVERY = re.compile(r"\b(?:python_files|testpaths)\b")

# The check scripts to look for, in order: the usual name, then the other common spellings of it.
_SCRIPT_NAMES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("typecheck", ("typecheck", "type-check", "check-types")),
    ("lint", ("lint",)),
    ("test", ("test", "test:unit")),
)


def is_python_test(path: str) -> bool:
    """``test_*.py`` or ``*_test.py``, the two names pytest itself looks for, outside vendored folders."""
    p = PurePosixPath(path)
    if p.suffix != ".py" or set(p.parts[:-1]) & _SKIP_PARTS:
        return False
    return p.name.startswith("test_") or p.name.endswith("_test.py")


def tested_name(path: str) -> str:
    """The part of a test file's name that names the module it tests."""
    stem = PurePosixPath(path).stem
    return stem[len("test_"):] if stem.startswith("test_") else stem.removesuffix("_test")


def has_custom_discovery(project_config: str | None) -> bool:
    return bool(project_config and _CUSTOM_DISCOVERY.search(project_config))


# Where pytest reads its settings, in its own order: the first file that has them is the only one used.
_PYTEST_CONFIGS = (("pytest.ini", "pytest"), (".pytest.ini", "pytest"), ("pyproject.toml", ""),
                   ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest"))


def pytest_testpaths(read: Callable[[str], str | None]) -> tuple[str, ...]:
    """The folders or files the project tells pytest its tests are in (``testpaths``), repo-relative.

    Empty when it names none, or when they can't be compared by name (a pattern, a path outside the
    repository, settings that don't parse): then no test file is ruled out.
    """
    for name, section in _PYTEST_CONFIGS:
        text = read(name)
        if text is None:
            continue
        try:
            if section:
                parser = configparser.ConfigParser(interpolation=None)
                parser.read_string(text)
                found = dict(parser[section]) if parser.has_section(section) else None
                if found is None and section == name.removeprefix(".").removesuffix(".ini"):
                    found = {}  # a pytest.ini counts even without the section
            else:
                found = tomllib.loads(text).get("tool", {}).get("pytest", {}).get("ini_options")
        except (configparser.Error, tomllib.TOMLDecodeError, AttributeError):
            return ()
        if found is None:
            continue
        raw: str | list = found.get("testpaths") or []
        paths = [str(p) for p in (raw.split() if isinstance(raw, str) else raw)]
        clean = [PurePosixPath(p.replace("\\", "/")) for p in paths]
        if any(c.is_absolute() or ".." in c.parts or set(str(c)) & set("*?[") for c in clean):
            return ()
        return tuple(c.as_posix() for c in clean)
    return ()


def inside(path: str, folders: Iterable[str]) -> bool:
    """Whether *path* is one of *folders*, or in one."""
    return any(f == "." or path == f or path.startswith(f + "/") for f in folders)


def uses_only_unittest(texts: Iterable[str | None]) -> bool:
    """Whether every test file is plain ``unittest``, so it runs without pytest installed. Unread is not plain."""
    seen = False
    for text in texts:
        if text is None or not _IMPORTS_UNITTEST.search(text) or _NAMES_PYTEST.search(text):
            return False
        seen = True
    return seen


def python_runner(tests: list[str], read: Callable[[str], str | None], *, configured: bool) -> str:
    """``pytest``, or ``unittest`` for an unconfigured project whose selected tests are all plain unittest."""
    return "unittest" if not configured and uses_only_unittest(read(t) for t in tests) else "pytest"


def has_python_tests(root: Path) -> bool:
    """Whether the checkout at *root* holds a Python test file. Bounded; never raises."""
    seen = 0
    try:
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in _SKIP_PARTS]
            if any(is_python_test(name) for name in files):
                return True
            seen += len(files)
            if seen > _MAX_WALKED:
                return False
    except OSError:
        return False
    return False


def check_scripts(scripts: dict[str, str]) -> list[tuple[str, str]]:
    """``(script name, kind)`` for each check a package defines, one per kind, placeholders left out."""
    found: list[tuple[str, str]] = []
    for kind, names in _SCRIPT_NAMES:
        name = next((n for n in names if n in scripts and not is_placeholder(scripts[n])), None)
        if name is not None:
            found.append((name, kind))
    return found


__all__ = [
    "check_scripts",
    "has_custom_discovery",
    "has_python_tests",
    "inside",
    "is_placeholder",
    "is_python_test",
    "pytest_testpaths",
    "python_runner",
    "tested_name",
    "uses_only_unittest",
]
