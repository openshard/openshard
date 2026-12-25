"""A long gap of blank lines in a verifier's output is cheap to read, and is read the same way as before."""

from __future__ import annotations

import random
import re

import pytest

from openshard.verification import failed_tests, setup_failure, tests_ran

MODULES = (setup_failure, failed_tests, tests_ran)
LINE_START = r"^[^\S\n]*"
# The two patterns whose earlier form differed by more than its line start.
EARLIER = {
    "_MISSING_MODULE": r"^\s*(?:.*[\\/])?python[\w.\-]*(?:\.exe)?: No module named ['\"]?[\w.\-]+['\"]?\s*$",
    "_UNITTEST": r"^Ran (?P<ran>\d+) tests? in [\d.]+s\s*\n+(?P<verdict>OK|NO TESTS RAN)(?: \((?P<detail>[^)\n]*)\))?",
}
SPACE = ("\n", "\n", "\n\n", "\n\n\n", "\r\n", "\r\n\r\n", "\r", "\x0c", "\x0b", "\x85", "\u2028", "\x1c", " ", "  ",
         "\t", "\xa0", " \n \n", "\n\x0c\n", "\u2028\n")
TEXT = (
    "Tests", "Tests:", "Tests  5 passed (5)", "Tests  1 failed | 4 passed (5)", "Tests: 3 passed, 3 total",
    "Test Suites: 1 failed, 2 total", "Test Files  1 failed (1)", "Errors  1 error", "5 passing", "2 failing",
    "1 pending", "3 passed", "4 flaky", "FAIL", "FAIL src/a.test.ts", "× c/d.test.mjs", "FAILED tests/test_a.py::test_x",
    "src/z.test.ts", "/usr/bin/python3.12: No module named 'x'", "a b/python: No module named z", "python",
    "sh: 1: foo: not found", "bash: pytest: command not found", "[pytest -q] not found", "[a", "] not found",
    "Error: Cannot find package '@a/b/c'", " [ERR_MODULE_NOT_FOUND]: Cannot find package 'q'",
    "Uncaught Error: Cannot find module 'x'", "No tests found, exiting with code 0", "Ran 3 tests in 0.1s", "OK",
    "OK (skipped=2)", "=== 3 passed, 1 skipped in 0.2s ===", "# pass 3", "ok pkg 0.1s", "\x1b[31m", "x", "1",
)


def _patterns() -> list[tuple[object, str, re.Pattern[str]]]:
    return [(m, name, p) for m in MODULES for name, p in vars(m).items() if isinstance(p, re.Pattern)]


def _earlier(name: str, pattern: re.Pattern[str]) -> re.Pattern[str]:
    return re.compile(EARLIER.get(name) or pattern.pattern.replace(LINE_START, r"^\s*"), pattern.flags)


def test_no_pattern_starts_by_running_over_blank_lines() -> None:
    every = [p for _, _, p in _patterns()] + list(setup_failure._TEST_RESULTS)
    assert not [p.pattern for p in every if p.pattern.startswith(r"^\s*")]
    assert sum(p.pattern.startswith(LINE_START) for p in every) >= 18


def _read(output: str) -> tuple[object, ...]:
    return (
        setup_failure.detect_setup_failure(1, output), setup_failure.rerun_setup_failure(1, output),
        setup_failure.reports_test_results(output), setup_failure.reported_test_results(output),
        setup_failure._summaries(output), tests_ran.tests_ran(output), tests_ran.not_a_pass(output),
        failed_tests.failing_test_ids(output),
    )


def test_every_answer_is_what_the_earlier_patterns_gave(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(7)
    logs = ["".join(rng.choice(SPACE if rng.random() < 0.6 else TEXT) for _ in range(rng.randint(1, 40)))
            for _ in range(3000)]
    logs += [f"{gap}{line}{gap}" for line in TEXT for gap in ("\n" * 50, "\r\n" * 50, " \n\x0c\n\u2028")]
    now = [_read(log) for log in logs]
    for module, name, pattern in _patterns():
        monkeypatch.setattr(module, name, _earlier(name, pattern))
    monkeypatch.setattr(setup_failure, "_TEST_RESULTS",
                        tuple(_earlier("", p) for p in setup_failure._TEST_RESULTS))
    for log, got in zip(logs, now, strict=True):
        assert _read(log) == got, repr(log)
    assert all(any(answer[i] for answer in now) for i in range(len(now[0])))  # each reader found something
