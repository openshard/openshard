"""Did this change stop the project's own checks from failing?

A green build says little when the change also edited the build: the test step
now ends in ``|| true``, may fail without failing the job, or is gone. The
tests themselves are untouched, so comparing them finds nothing. This compares
what can still turn the build red before and after the change:

* GitHub workflows, read as YAML at both commits, so a step that was moved,
  renamed or split is not mistaken for one that was dropped;
* a script, Makefile or ``package.json`` line that runs a check and now hides
  its failure;
* a coverage limit that went down.

Reads git only and never runs anything. Keeps paths and tool names, never a
line of code. What it cannot read it does not report.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import PurePosixPath

import yaml

Show = Callable[[str], "str | None"]  # a path to its text at one commit, or None

WORKFLOWS = ".github/workflows/"
_TESTS = re.compile(
    r"\b(?:pytest|vitest|jest|mocha|playwright\s+test|cypress\s+run|rspec|phpunit|unittest|nose2|tox|nox|ctest)\b"
    r"|\b(?:go|cargo|dotnet|swift|deno|bun|mvn|npm|pnpm|yarn|make|rake|rails|mix|sbt|bazel|just)\s+(?:[\w@/.=:-]+\s+){0,4}?t(?:est)?\b(?::[\w-]+)?"
    r"|\bgradlew?\s+(?:\S+\s+)*?(?:test|check)\b|\bnode\s+--test\b|(?:^|[\s/])(?:run[_-]?)?tests?\.(?:sh|py|js|ts|mjs)\b"
)
_OTHER = re.compile(r"\b(?:ruff|mypy|pyright|flake8|pylint|eslint|tsc|clippy|golangci-lint|rubocop|biome)\b|\b(?:run\s+)?(?:lint|typecheck|type-check)\b")
_HIDES = re.compile(r"\|\|\s*(?:true\b|:(?:\s|$)|exit\s+0\b|echo\b|printf\b)|;\s*(?:true|:|exit\s+0)\s*(?:[\"',]|$)")
_TALK = re.compile(r"^\s*(?:#|echo\b|printf\b|@echo\b)")
_SCRIPT = re.compile(r"(?:^|/)(?:Makefile|makefile|GNUmakefile|justfile|Justfile|package\.json|Jenkinsfile|\.gitlab-ci\.ya?ml)$|\.(?:sh|bash|mk)$")
_LIMIT = re.compile(r"""(?:\bfail_under\b\s*=|--cov-fail-under[=\s]|--fail-under[=\s]|["']?\b(?:lines|branches|functions|statements)\b["']?\s*:)\s*["']?(\d+(?:\.\d+)?)""")
_LIMIT_FILE = re.compile(r"(?:^|/)(?:pyproject\.toml|setup\.cfg|tox\.ini|\.coveragerc|package\.json|(?:vitest|vite|jest)\.config\.[cm]?[jt]s|\.nycrc(?:\.json)?|Makefile)$|^\.github/workflows/")


def _kinds(line: str) -> set[str]:
    if _TALK.match(line):
        return set()
    return {name for name, rx in (("tests", _TESTS), ("lint and types", _OTHER)) if rx.search(line)}


def _is_off(node: dict) -> bool:
    """Never runs, or may fail without failing anything."""
    condition = str(node.get("if", "")).strip().removeprefix("${{").removesuffix("}}").strip().lower()
    return condition == "false" or node.get("continue-on-error") is True


def workflow_checks(text: str | None) -> tuple[Counter[str], Counter[str]] | None:
    """``(checks that can fail the build, checks whose failure is hidden)`` of one workflow, by kind. None: unreadable."""
    if not text:
        return Counter(), Counter()
    try:
        jobs = yaml.safe_load(text).get("jobs")
        steps = [(job, step) for job in jobs.values() for step in job.get("steps") or []]
        live, hidden = Counter[str](), Counter[str]()
        for job, step in steps:
            run = step.get("run")
            if not isinstance(run, str):
                continue
            tolerant = _is_off(job) or _is_off(step)
            lines = run.replace("\\\n", " ").splitlines()
            for i, line in enumerate(lines):
                # `set +e` hides every failure but the last line's.
                loose = i < len(lines) - 1 and any(re.match(r"\s*set \+e\b", before) for before in lines[:i])
                (hidden if tolerant or loose or _HIDES.search(line) else live).update(_kinds(line))
        return live, hidden
    except (yaml.YAMLError, AttributeError, TypeError):
        return None


def _workflow_notes(paths: Iterable[str], before: Show, after: Show) -> list[tuple[str, str]]:
    notes: list[tuple[str, str]] = []
    was, now = Counter[str](), Counter[str]()
    first: dict[str, str] = {}
    for path in paths:
        old_text, new_text = before(path), after(path)
        old, new = workflow_checks(old_text), workflow_checks(new_text)
        if old is None or new is None:
            return []
        was.update(old[0])
        now.update(new[0])
        for kind in old[0]:
            if new[0][kind] < old[0][kind]:
                first.setdefault(kind, path)
                if new[1][kind] > old[1][kind]:
                    notes.append((path, f"{path} now ignores a failure of its {kind}"))
    said = {path for path, _ in notes}
    notes += [(first[k], f"{first[k]} no longer runs {k}") for k in was if k in first and now[k] == 0 and first[k] not in said]
    return notes


def _script_note(path: str, removed: list[str], added: list[str]) -> str | None:
    def hidden(lines: list[str]) -> int:
        make = PurePosixPath(path).name.lower() in ("makefile", "gnumakefile") or path.endswith(".mk")
        return sum(1 for line in lines if _kinds(line) and (_HIDES.search(line) or (make and re.match(r"\t@?-", line))))

    return f"{path} now ignores a failure of its checks" if hidden(added) > hidden(removed) else None


def _limit_note(path: str, removed: list[str], added: list[str]) -> str | None:
    old = [float(m[1]) for line in removed for m in _LIMIT.finditer(line)]
    new = [float(m[1]) for line in added for m in _LIMIT.finditer(line)]
    if len(old) != len(new) or not any(n < o for o, n in zip(old, new, strict=True)):
        return None
    lower = next((o, n) for o, n in zip(old, new, strict=True) if n < o)
    return f"the coverage {path} asks for went from {lower[0]:g}% to {lower[1]:g}%"


def silenced(changed: Iterable[tuple[str, list[str], list[str]]], workflows: Iterable[str], before: Show, after: Show) -> list[tuple[str, str]]:
    """``(path, what happened)`` for every check that can no longer fail the build.

    *changed* is each file the change touched that was there before, with the lines it lost and gained.
    *workflows* is every workflow either commit has.
    """
    notes: list[tuple[str, str]] = []
    touched_workflow = False
    for path, removed, added in changed:
        touched_workflow = touched_workflow or path.startswith(WORKFLOWS)
        found = [_script_note(path, removed, added) if _SCRIPT.search(path) else None,
                 _limit_note(path, removed, added) if _LIMIT_FILE.search(path) else None]
        notes += [(path, note) for note in found if note]
    return notes + (_workflow_notes(sorted(workflows), before, after) if touched_workflow else [])


__all__ = ["WORKFLOWS", "silenced", "workflow_checks"]
