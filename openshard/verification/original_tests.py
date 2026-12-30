"""Do the tests that existed before the change still pass on the changed code?

A passing suite says little when the change also edited that suite. A test can
be made to pass by mocking what it checks, returning before the assertion,
swallowing the failure, loosening it, or loading a fixture that replaces the
real code. Reading the diff for each of those is a losing game, so this runs
the question instead: take the changed code, put the test files back as they
were, and run the same checks again.

* ``passed`` -- the original tests pass on the new code, whatever was edited;
* ``failed`` -- they do not. The change may be right and the old test out of
  date, or the test may have been bent to fit a bug. Nothing here can tell, so
  a person looks: the caller holds the pass back and names the tests;
* ``not_run`` -- they could not be run here (no isolated copy, a missing
  dependency, a timeout). Said, and never read as either answer.

Only runs when a check passed and the change touched something the existing
tests depend on: a test file that was there before, a helper beside the tests,
a recorded answer (a snapshot or golden file), or the test runner's own settings. A change that only adds new test files
costs nothing extra. Always in an isolated copy, never the user's checkout.
Keeps test names, never output. Never raises.
"""

from __future__ import annotations

import configparser
import shutil
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from openshard.util.git import run_git
from openshard.verification.find_tests import is_python_test, python_runner
from openshard.verification.gaming_signals import is_test_path
from openshard.verification.own_runner import without_new_files

if TYPE_CHECKING:
    from openshard.verification.post_session import CheckRun, PlannedCheck

PASSED = "passed"
FAILED = "failed"
NOT_RUN = "not_run"
STATUSES = frozenset({PASSED, FAILED, NOT_RUN})
MAX_FILES = 40
MAX_BUILT = 200
MAX_BUILT_BYTES = 50_000_000
_BUILT = (".py", ".so", ".pyd")
_PY_SETTINGS = frozenset({"pyproject.toml", "pytest.ini", ".pytest.ini", "setup.cfg", "tox.ini"})
_JS_SETTINGS = ("vitest.config.", "vitest.workspace.", "jest.config.", "playwright.config.", ".mocharc.")
_JS_TOOLS = frozenset({"pnpm", "yarn", "npm", "bun"})
# Recorded answers a test compares with. Rewriting one hides a bug as well as rewriting the test does.
_ANSWER_DIRS = frozenset({"__snapshots__", "snapshots", "testdata", "golden", "goldens", "expected"})
_ANSWER_NAMES = (".snap", ".golden", ".ambr", ".approved.txt")
_CODE_NAMES = (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go")
_USAGE_ERRORS = frozenset({4, 5})  # pytest: bad arguments, nothing collected


def _pytest_settings(name: str, text: str | None) -> object:
    """The part of a Python settings file pytest reads, or the whole text when it does not parse."""
    if not text:
        return None
    try:
        if name == "pyproject.toml":
            return tomllib.loads(text).get("tool", {}).get("pytest")
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(text)
        return {s: dict(parser[s]) for s in ("pytest", "tool:pytest") if parser.has_section(s)} or None
    except (tomllib.TOMLDecodeError, configparser.Error, AttributeError):
        return text


def _is_settings(root: Path, base: str, target: str, path: str) -> bool:
    name = PurePosixPath(path).name
    if name.startswith(_JS_SETTINGS):
        return True
    if name not in _PY_SETTINGS:
        return False
    before, after = (_pytest_settings(name, run_git(root, ["show", f"{rev}:{path}"])) for rev in (base, target))
    return before != after


def _is_answer(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return path.endswith(_ANSWER_NAMES) or (not path.endswith(_CODE_NAMES) and not _ANSWER_DIRS.isdisjoint(parts[:-1]))


def touched(root: Path, base: str, target: str) -> tuple[list[str], list[str]] | None:
    """``(files to put back, files to take away)``, or ``None`` when the existing tests were left alone."""
    out = run_git(root, ["diff", "--name-status", "--no-renames", "-z", base, target, "--"])
    if not out:
        return None
    parts = out.split("\0")
    back: list[str] = []
    away: list[str] = []
    matters = False
    for status, path in zip(parts[::2], parts[1::2], strict=False):
        answer = _is_answer(path)
        if not answer and not is_test_path(path) and not _is_settings(root, base, target, path):
            continue
        (away if status == "A" else back).append(path)
        # A new, ordinary test file, or a new recorded answer, changes nothing about the tests that were already there.
        plain_new_test = status == "A" and PurePosixPath(path).name != "conftest.py" and (answer or _names_a_test(path))
        matters = matters or not plain_new_test
    return (back, away) if matters else None


def _names_a_test(path: str) -> bool:
    name = PurePosixPath(path).name
    return is_python_test(path) or ".test." in name or ".spec." in name or name.endswith("_test.go")


def _restore(root: Path, copy: Path, base: str, back: list[str], away: list[str]) -> bool:
    """Put the original test files into *copy*. git does it, so a symlink can never lead out of the copy."""
    for args, paths in ((["checkout", base, "--"], back), (["rm", "-q", "-f", "--"], away)):
        for start in range(0, len(paths), 200):
            if run_git(copy, ["--literal-pathspecs", *args, *paths[start:start + 200]]) is None:
                return False
    return True


def _bring_built_modules(root: Path, copy: Path) -> None:
    """Copy in the modules a build left beside the project's code (a generated ``_version.py``, a compiled extension).

    git ignores them, so a fresh copy has none and nothing imports. Only modules in a folder that holds
    tracked code, never a test, a link or any other ignored file (a ``.env`` stays where it is).
    """
    ignored = run_git(root, ["ls-files", "-o", "-i", "--exclude-standard", "-z"])
    tracked = {str(PurePosixPath(p).parent) for p in (run_git(root, ["ls-files", "-z"]) or "").split("\0") if p.endswith(".py")}
    built = [p for p in (ignored or "").split("\0") if p.endswith(_BUILT) and str(PurePosixPath(p).parent) in tracked and not is_test_path(p)]
    for path in built[:MAX_BUILT]:
        source, target = root / path, copy / path
        if source.is_symlink() or not source.is_file() or target.exists() or source.stat().st_size > MAX_BUILT_BYTES:
            continue
        if target.parent.is_dir() and target.parent.resolve().is_relative_to(copy.resolve()):
            shutil.copyfile(source, target)


def _original_argv(root: Path, base: str, argv: list[str], back: list[str], away: list[str],
                   existed: set[str]) -> list[str] | None:
    """*argv* pointed at the original files: the ones it named that existed, plus every one the change touched."""
    named = [a for a in argv if is_python_test(a)]
    if argv[1:2] != ["-m"] or argv[2:3] not in (["pytest"], ["unittest"]) or not named:
        return without_new_files(argv, existed, away)
    files = sorted({f for f in (*named, *(p for p in back if is_python_test(p))) if f in existed})[:MAX_FILES]
    if not files:
        return None
    runner = python_runner(files, lambda p: run_git(root, ["show", f"{base}:{p}"]), configured=argv[2] == "pytest")
    options = [a for a in argv[3:] if a not in named]
    return [*argv[:2], runner, *options, *files]


def original_tests(root: Path, base: str | None, target: str, results: list[CheckRun], *, timeout: float,
                   ran_in_place: bool, on_start: Callable[[PlannedCheck], None] | None = None) -> dict | None:
    """The attestation's ``original_tests`` entry, or ``None`` when there was nothing to ask. Never raises."""
    try:
        return _original_tests(root, base, target, results, timeout=timeout, ran_in_place=ran_in_place,
                               on_start=on_start)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"status": NOT_RUN, "failed_tests": []}


def _original_tests(root: Path, base: str | None, target: str, results: list[CheckRun], *, timeout: float,
                    ran_in_place: bool, on_start: Callable[[PlannedCheck], None] | None) -> dict | None:
    from openshard.verification.commit_checkout import commit_checkout

    ran_well = [r.check for r in results if r.status == PASSED]
    passed = [c for c in ran_well if c.kind == "test"]
    start = base or (run_git(root, ["rev-parse", "--verify", "--quiet", f"{target}^"]) or "").strip()
    # A command of an unknown kind may be the tests. Whether it is can't be told, so it is said, not skipped.
    if not start or not (passed or any(c.kind == "other" for c in ran_well)):
        return None
    files = touched(root, start, target)
    if files is None:
        return None
    back, away = files
    not_run: dict = {"status": NOT_RUN, "failed_tests": []}
    existed = set((run_git(root, ["ls-tree", "-r", "--name-only", "-z", start]) or "").split("\0"))
    if not any(map(is_test_path, existed)):
        return None  # there were no tests before this change
    checks = []
    for check in passed:
        argv = _original_argv(root, start, list(check.argv), back, away, existed)
        if argv is not None:
            checks.append(replace(check, argv=argv, name=f"original tests: {check.name}"))
    if not checks:
        return not_run
    prepare_js = any(c.argv[0] in _JS_TOOLS for c in checks)
    with commit_checkout(root, target, prepare_js=prepare_js, force_isolated=True) as copy:
        if not copy.ready or copy.path is None:
            return not_run
        # The pass being questioned came from the user's own checkout, which can hold files git does
        # not (a .env, a build). Only a copy that repeats that pass can say anything about the originals.
        if ran_in_place:
            _bring_built_modules(root, copy.path)
        if ran_in_place and any(r.status != PASSED for r in _run(passed, copy.path, copy.env, timeout)):
            return not_run
        if not _restore(root, copy.path, start, back, away):
            return not_run
        ran = _run(checks, copy.path, copy.env, timeout, on_start)
    failed = [r for r in ran if r.status == FAILED and r.exit_code not in _USAGE_ERRORS]
    if failed:
        names = list(dict.fromkeys(t for r in failed for t in r.failed_tests))[:5]
        return {"status": FAILED, "failed_tests": names}
    return {"status": PASSED, "failed_tests": []} if all(r.status == PASSED for r in ran) else not_run


def _run(checks: list[PlannedCheck], copy: Path, env: dict[str, str], timeout: float,
         on_start: Callable[[PlannedCheck], None] | None = None) -> list[CheckRun]:
    from openshard.verification.post_session import run_checks

    # Every one of these already ran under the caller's rules, so none needs asking about again.
    return run_checks(checks, copy, approve=True, timeout=timeout, stream=False, env=env or None, on_start=on_start)


__all__ = ["FAILED", "NOT_RUN", "PASSED", "STATUSES", "original_tests", "touched"]
