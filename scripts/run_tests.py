#!/usr/bin/env python3
"""Run the tests that matter for a change, in parallel, on a laptop or in an agent session.

    python scripts/run_tests.py               # quick: tests closest to what changed
    python scripts/run_tests.py --plan        # what the pull request gate would run
    python scripts/run_tests.py --all         # every test
    python scripts/run_tests.py --list        # print the choice, run nothing
    python scripts/run_tests.py -- -k name    # anything after -- goes to pytest

``python -m pytest`` runs about 14,000 tests one at a time. This runs the
parallel-safe files with pytest-xdist and then the capture-service files one at
a time, as CI does (scripts/ci/select_tests.py, docs/ci.md).

*Quick* is a first check, not proof. It runs the invariant suite, the changed
test files, the test files that import a changed module directly, and the test
files that name a changed file which is not Python. A test that reaches the
change only through another module is left to the pull request gate. The last
line says how many test files were not run.

A change means everything since this branch left main: commits, uncommitted
edits and new files.
"""
from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "ci"))

import select_tests  # noqa: E402

DEFAULT_BASE = "origin/main"


def _git(root: Path, *args: str) -> list[str]:
    out = subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8").stdout
    return [name for name in out.split("\x00") if name]


def changed_files(root: Path, base: str) -> list[str]:
    """Files that differ from where this branch left *base*, uncommitted and new files included."""
    fork = subprocess.run(["git", "merge-base", base, "HEAD"], cwd=root, check=True, capture_output=True,
                          text=True).stdout.strip()
    # --no-renames: a moved file counts under both names, so tests of the old one still run.
    tracked = _git(root, "diff", "--name-only", "--no-renames", "-z", fork)
    return sorted({*tracked, *_git(root, "ls-files", "--others", "--exclude-standard", "-z")})


def quick_files(changed: list[str], graph: select_tests.ModuleGraph, root: Path) -> set[str]:
    """The invariant suite plus the test files closest to *changed*. Documentation alone selects nothing."""
    code = [rel for rel in changed if select_tests.classify(rel) != "docs"]
    if not code:
        return set()
    tests = graph.test_modules()
    chosen = {rel for rel in select_tests.INVARIANT_TEST_FILES if (root / rel).exists()}
    by_name: set[str] = set()
    for rel in code:
        module = select_tests.module_name_for(rel)
        if module is None:
            by_name.add(Path(rel).name)
            continue
        near = {module, *graph.dependents.get(module, ())}
        chosen |= {tests[name] for name in near if name in tests}
    if by_name:
        for rel in tests.values():
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
            if any(name in text for name in by_name):
                chosen.add(rel)
    return chosen


def choose(mode: str, changed: list[str], root: Path) -> tuple[list[str], list[str], int]:
    """``(parallel files, one-at-a-time files, how many test files exist)`` for *mode*."""
    graph = select_tests.ModuleGraph.build(root)
    everything = set(graph.test_modules().values())
    if mode == "all":
        chosen = everything
    elif mode == "plan":
        plan = select_tests.make_plan(changed, graph, root) if changed else None
        chosen = {*plan.fast_files, *plan.service_files} if plan else set()
    else:
        chosen = quick_files(changed, graph, root)
    serial = set(select_tests.SERVICE_TEST_FILES)
    return sorted(chosen - serial), sorted(chosen & serial), len(everything)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    which = ap.add_mutually_exclusive_group()
    which.add_argument("--plan", dest="mode", action="store_const", const="plan",
                       help="run what the pull request gate would run")
    which.add_argument("--all", dest="mode", action="store_const", const="all", help="run every test")
    ap.add_argument("--base", default=DEFAULT_BASE, help=f"compare with this ref (default {DEFAULT_BASE})")
    ap.add_argument("-n", "--workers", default="auto", help="parallel workers (default: one per CPU)")
    ap.add_argument("--list", action="store_true", help="print the chosen files and stop")
    ap.add_argument("pytest_args", nargs="*", help="after --: passed to pytest")
    args = ap.parse_args(argv)
    mode = args.mode or "quick"

    changed: list[str] = []
    if mode != "all":
        try:
            changed = changed_files(REPO_ROOT, args.base)
        except subprocess.CalledProcessError as exc:
            print(f"cannot compare with {args.base}: {(exc.stderr or '').strip()}\n"
                  "Fetch it, name another ref with --base, or use --all.", file=sys.stderr)
            return 2
    parallel, serial, total = choose(mode, changed, REPO_ROOT)
    count = len(parallel) + len(serial)
    summary = f"{mode}: {count} of {total} test files for {len(changed)} changed files"
    if mode == "all":
        summary = f"all: {total} test files"
    if args.list:
        print("\n".join([*parallel, *serial]))
        print(summary, file=sys.stderr)
        return 0
    if not count:
        print(f"{summary}; nothing to run")
        return 0
    if parallel and importlib.util.find_spec("xdist") is None:
        print('pytest-xdist is not installed; run: pip install -e ".[dev]"', file=sys.stderr)
        return 2

    print(summary, flush=True)
    codes = []
    for files, extra in ((parallel, ["-n", args.workers]), (serial, [])):
        if files:
            codes.append(subprocess.run([sys.executable, "-m", "pytest", "-q", *extra, *files, *args.pytest_args],
                                        cwd=REPO_ROOT, check=False).returncode)
    # 5: a filter after -- matched nothing in one of the two groups. Only a failure when neither ran a test.
    failed = [code for code in codes if code not in (0, 5)]
    result = failed[0] if failed else (0 if 0 in codes else 5)
    left = total - count
    print(f"{'passed' if result == 0 else 'NOT passed'}: {count} test files run, {left} not run"
          + (" (the pull request gate decides on those)" if left else ""))
    return result


if __name__ == "__main__":
    sys.exit(main())
