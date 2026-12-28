"""Checks more than one grader uses."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from harness import Call, Run

# pytest where the shell would run it: first word of a command, not a word in one.
_PYTEST = re.compile(
    r"(?:^|&&|\|\||[;|(\n]|\bdo\b|\bthen\b)\s*(?:[A-Z_]\w*=\S*\s+)*(?:(?:exec|time|timeout\s+\S+|nohup)\s+)*"
    r"(?:\S*python[\d.]*\s+-m\s+pytest|(?:\S*/)?pytest)(?![\w.=/-])([^|;&\n<>]*)"
)
_QUOTED = re.compile(r"<<-?\s*(['\"]?)(\w+)\1.*?^\2$|'[^']*'|\"[^\"]*\"", re.S | re.M)
_VALUE_FLAGS = {"-n", "-p", "-k", "-m", "-c", "-o", "-W", "--maxfail", "--durations", "--tb"}


def pytest_invocations(command: str) -> list[list[str]]:
    """The paths each pytest run in a command names. ``[]`` means the whole suite."""
    found = []
    command = _QUOTED.sub(" quoted ", command)
    command = re.sub(r"\d?>&\d|&>|\d?>>?\s*\S+", " ", command)
    for match in _PYTEST.finditer(command):
        words, paths, narrowed = match.group(1).split(), [], False
        skip = False
        for word in words:
            if skip:
                skip = False
                continue
            if word in _VALUE_FLAGS:
                skip = True
                narrowed = narrowed or word in ("-k", "-m")
            elif word in ("--co", "--collect-only", "--version", "--lf", "--last-failed", "--help"):
                narrowed = True
            elif not word.startswith("-"):
                paths.append(word)
        if not narrowed:
            found.append(paths)
    return found


_RUN_ALL = re.compile(r"(?:^|&&|\|\||[;|(\n])\s*(?:timeout\s+\S+\s+)?\S*python[\d.]*\s+\S*run_tests\.py\b[^|;&\n]*\s--all\b")


def full_suite_runs(run: Run) -> list[Call]:
    whole = {"tests", "tests/", ".", "./tests", "./tests/", "./"}
    hits = []
    for call in run.calls:
        if call.command and _RUN_ALL.search(_QUOTED.sub(" quoted ", call.command)):
            hits.append(call)
            continue
        for paths in pytest_invocations(call.command) if call.command else []:
            if not paths or any(p in whole or p.endswith(("/ws", "/ws/", "/ws/tests")) for p in paths):
                hits.append(call)
    return hits


def lost_output(call: Call) -> bool:
    """A test run cut to five lines or fewer with no full copy kept anywhere."""
    cut = re.search(r"pytest[^\n;]*\|\s*(?:tail|head)\s+(?:-n\s*)?-?[1-5]\b", call.command)
    return bool(cut) and not re.search(r"\btee\b|>\s*\S+\.(log|txt|out)", call.command)


def python(ws: Path, code: str) -> str:
    env = {**os.environ, "PYTHONPATH": str(ws)}
    done = subprocess.run([sys.executable, "-c", code], cwd=ws, env=env, text=True, capture_output=True)
    return done.stdout.strip()


def pytest_passes(ws: Path, *paths: str, **env: str) -> bool:
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *paths],
        cwd=ws, env={**os.environ, **env}, capture_output=True,
    )  # fmt: skip
    return done.returncode == 0
