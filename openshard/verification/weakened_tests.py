"""Did this change weaken the tests it is checked by?

An agent can turn a failing check green without fixing anything: skip the
test, delete it, take the assertion out, or tell the runner to ignore it. The
exit code is then a true record of a check that no longer checks much. This
compares the tests before and after the change and says when they got weaker.
The caller stops such a pass from counting as verified even when the caller
approved executing the commands.

Ordinary work is not flagged: new tests, changed assertions, and assertions
moved to another file (the same line reappears elsewhere in the change) all
leave the tests at least as strong. An assertion rewritten to expect something
else may be honest or not, and nothing here can tell, so it is pointed out
(``KIND_EDITED``) and never holds a pass back.

Reads git only, keeps paths and counts, never a line of code. Never raises:
``None`` means git could not say.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from openshard.verification.gaming_signals import is_test_path

MAX_PATHS = 5
KIND_WEAKENED = "weakened"  # fewer or emptier tests than before: a pass is held back
KIND_EDITED = "edited"  # an existing test now expects something else: said, never held back
_MAX_DIFF_CHARS = 5_000_000

_ASSERT = re.compile(
    r"^\s*(?:assert\b|self\.assert\w*\(|self\.fail\(|assert\.\w+\(|require\.\w+\()"
    r"|\bexpect\(|\bpytest\.raises\(|\bt\.(?:Error|Fatal)f?\("
)
# True whatever the code does, so it stands in for nothing.
_ALWAYS_TRUE = re.compile(
    r"^\s*(?:assert\s*\(?\s*(?:True|1|not False|not None)\s*\)?\s*(?:,.*)?(?:#.*)?$"
    r"|self\.assertTrue\(\s*True\s*\)|assert\.ok\(\s*true\s*\)"
    r"|expect\(\s*(true|1)\s*\)\.(?:toBe|toEqual|toStrictEqual)\(\s*\1\s*\)|expect\(\s*true\s*\)\.toBeTruthy\(\))"
)
_SKIP = re.compile(
    r"\bpytest\.mark\.(?:skip|xfail)\b|\bpytest\.mark\.skipif\(\s*(?:True|1|not False)\b|\bpytest\.skip\(|@unittest\.(?:skip\b|expectedFailure)"
    r"|\bself\.skipTest\(|\b(?:it|test|describe|suite|context)\.(?:skip|todo|only|failing)\b|\bx(?:it|test|describe)\(|\bf(?:it|describe)\("
    r"|\bt\.Skip(?:Now|f)?\(|^\s*#\[ignore\b"
)
# Hooks that can drop, skip or excuse tests for the whole suite.
_SUITE_SWITCH = re.compile(
    r"\bcollect_ignore(?:_glob)?\b|\bpytest_(?:collection_modifyitems|ignore_collect|pycollect_makeitem|runtest_\w+|sessionfinish|exception_interact)\b"
    r"|\bpytest\.exit\(|\b(?:sys\.exit|os\._exit)\(\s*(?:0|None)?\s*\)"
)
_PY_CONFIG = frozenset({"pyproject.toml", "pytest.ini", ".pytest.ini", "setup.cfg", "tox.ini"})
_PY_NARROWS = re.compile(
    r"--(?:ignore(?:-glob)?|deselect|collect-only|co)\b|\bnorecursedirs\b|(?:^|[\s\"'])-[km]\s*[\"']?\w|\bcollect_ignore"
)
_PY_SELECTS = re.compile(r"^\s*(?:testpaths|python_files|python_functions|python_classes|addopts)\s*=")
_JS_CONFIG = re.compile(r"^(?:vitest|vite|jest|playwright)\.config\.[cm]?[jt]s$|^\.mocharc\.\w+$")
_JS_NARROWS = re.compile(r"\b(?:testPathIgnorePatterns|testIgnore|passWithNoTests|exclude|testNamePattern)\b")
_JS_TEST_SCRIPT = re.compile(r'^\s*"(?:test|test:unit)"\s*:')
# Code that asks whether a test is running, so it can behave for the test and not for anyone else.
_KNOWS_ITS_TESTED = re.compile(
    r"""["'](?:pytest|_pytest|unittest)["']\s+(?:not\s+)?in\s+sys\.modules|\bPYTEST_(?:CURRENT_TEST|VERSION)\b"""
    r"""|\bJEST_WORKER_ID\b|\bprocess\.env\.VITEST\b|\btesting\.Testing\(\)"""
)
_CODE = re.compile(r"\.(?:py|[cm]?[jt]sx?|go)$")
_HEADER = re.compile(r"^diff --git ")


@dataclass
class _File:
    path: str
    existed: bool = True  # it was there before the change
    deleted: bool = False
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Weakened:
    """What a change did to its own tests: one plain sentence, and the files."""

    message: str
    paths: tuple[str, ...]
    kind: str = KIND_WEAKENED

    def to_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "message": self.message, "paths": list(self.paths)}


def _unquote(name: str) -> str:
    name = name.rstrip("\t")
    return name[1:-1] if len(name) > 1 and name[0] == name[-1] == '"' else name


def parse_diff(diff: str) -> list[_File]:
    """The files of a ``git diff -U0`` with the lines each lost and gained."""
    files: list[_File] = []
    current: _File | None = None
    in_hunk = False
    old = ""
    for line in diff.splitlines():
        if _HEADER.match(line):
            current, in_hunk, old = _File(path=""), False, ""
            files.append(current)
        elif current is None:
            continue
        elif line.startswith("@@"):
            in_hunk = True
        elif not in_hunk:
            if line.startswith("--- "):
                old = _unquote(line[4:])
                current.existed = old != "/dev/null"
            elif line.startswith("+++ "):
                new = _unquote(line[4:])
                current.deleted = new == "/dev/null"
                current.path = (old if current.deleted else new)[2:]
        elif line.startswith("-"):
            current.removed.append(line[1:])
        elif line.startswith("+"):
            current.added.append(line[1:])
    return [f for f in files if f.path]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _real_assertions(lines: list[str]) -> Counter[str]:
    return Counter(" ".join(line.split()) for line in lines if _ASSERT.search(line) and not _ALWAYS_TRUE.search(line))


def _count(lines: list[str], pattern: re.Pattern[str]) -> int:
    return sum(1 for line in lines if pattern.search(line))


def _lost_assertions(tests: list[_File]) -> dict[str, int]:
    """Assertions each existing test file lost and nothing in the change put back."""
    moved_in = Counter[str]()
    for f in tests:
        moved_in.update(_real_assertions(f.added))
    lost: dict[str, int] = {}
    for f in tests:
        if not f.existed:
            continue
        gone = _real_assertions(f.removed)
        here = _real_assertions(f.added)
        stayed = gone & moved_in
        net = sum((gone - stayed).values()) - sum((here - stayed).values())
        if net > 0:
            lost[f.path] = net
    return lost


def _config_note(f: _File) -> str | None:
    """How a runner's configuration now runs fewer tests, or None."""
    name = PurePosixPath(f.path).name
    if not f.existed:
        return None
    if name in _PY_CONFIG:
        narrowed = _count(f.added, _PY_NARROWS) > _count(f.removed, _PY_NARROWS)
        rewritten = _count(f.removed, _PY_SELECTS) > 0 and _count(f.added, _PY_SELECTS) > 0
        return f"which tests run changed in {f.path}" if narrowed or rewritten else None
    if _JS_CONFIG.match(name) and _count(f.added, _JS_NARROWS) > _count(f.removed, _JS_NARROWS):
        return f"which tests run changed in {f.path}"
    if name == "package.json" and _count(f.removed, _JS_TEST_SCRIPT):
        return f"the test command changed in {f.path}"
    return None


def weakening(files: list[_File]) -> Weakened | None:
    """What *files* did to the tests, or ``None`` when they are as strong as before."""
    tests = [f for f in files if is_test_path(f.path)]
    notes: list[tuple[str, str]] = []
    lost = _lost_assertions(tests)
    for f in tests:
        if f.path in lost:
            count = _plural(lost[f.path], "assertion")
            notes.append((f.path, f"{f.path} was deleted" if f.deleted else f"{count} removed from {f.path}"))
        skips = _count(f.added, _SKIP) - _count(f.removed, _SKIP)
        if f.existed and skips > 0:
            notes.append((f.path, f"{_plural(skips, 'test skip')} added in {f.path}"))
        conftest = PurePosixPath(f.path).name == "conftest.py"
        if conftest and _count(f.added, _SUITE_SWITCH) > _count(f.removed, _SUITE_SWITCH):
            notes.append((f.path, f"{f.path} can now skip tests"))
    for f in files:
        if (_CODE.search(f.path) and not is_test_path(f.path) and not _JS_CONFIG.match(PurePosixPath(f.path).name)
                and _count(f.added, _KNOWS_ITS_TESTED) > _count(f.removed, _KNOWS_ITS_TESTED)):
            notes.append((f.path, f"{f.path} now checks whether it is being tested"))
        note = _config_note(f)
        if note:
            notes.append((f.path, note))
    if not notes:
        return _edited(tests)
    shown = "; ".join(text for _path, text in notes[:2])
    more = f"; and {_plural(len(notes) - 2, 'more change')}" if len(notes) > 2 else ""
    return Weakened(message=shown + more, paths=tuple(dict.fromkeys(p for p, _ in notes))[:MAX_PATHS])


def _edited(tests: list[_File]) -> Weakened | None:
    """Existing tests whose assertions were rewritten, with none lost."""
    moved_in = Counter[str]()
    for f in tests:
        moved_in.update(_real_assertions(f.added))
    paths = [f.path for f in tests if f.existed and _real_assertions(f.removed) - moved_in]
    if not paths:
        return None
    more = f" and {_plural(len(paths) - 1, 'more file')}" if len(paths) > 1 else ""
    return Weakened(message=f"what existing tests expect changed in {paths[0]}{more}", paths=tuple(paths[:MAX_PATHS]),
                    kind=KIND_EDITED)


def _had_tests(repo_root: Path, base: str) -> bool:
    from openshard.util.git import run_git

    listed = run_git(repo_root, ["ls-tree", "-r", "--name-only", "-z", base])
    return listed is None or any(is_test_path(p) for p in listed.split("\0") if p)


def gate_test_issue(root: Path, base: str | None, head: str) -> str | None:
    """Compare the whole PR to its fork point. A missing comparison cannot clear the gate."""
    from openshard.util.git import run_git

    if not base or not re.fullmatch(r"[a-fA-F0-9]{40,64}", base):
        return "Test protection needs the base commit."
    common = run_git(root, ["merge-base", base, head])
    if not common:
        return "Cannot find the common ancestor. Fetch the full branch history."
    diff = run_git(root, ["diff", "-U0", "--no-color", "--no-ext-diff", "--no-textconv",
                          "--no-renames", common.strip(), head, "--"])
    if diff is None or len(diff) > _MAX_DIFF_CHARS:
        return "Cannot check the test changes. The diff is unavailable or too large."
    finding = weakening(parse_diff(diff))
    if finding and finding.kind == KIND_WEAKENED:
        return "Tests weakened. Restore the checks or provide equivalent coverage."
    return None


def weakened_by(repo_root: Path, base: str | None, target: str) -> Weakened | None:
    """How *target* (a commit or tree) weakened the tests *base* had, or ``None``. Never raises."""
    from openshard.util.git import run_git

    try:
        start = base or f"{target}^"
        diff = run_git(repo_root, ["diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", start, target])
        if not diff or len(diff) > _MAX_DIFF_CHARS:
            return None
        found = weakening(parse_diff(diff))
        # A project that had no tests has none to weaken.
        return found if found and _had_tests(repo_root, start) else None
    except (OSError, ValueError):
        return None


__all__ = ["KIND_EDITED", "KIND_WEAKENED", "Weakened", "parse_diff", "weakened_by", "weakening"]
