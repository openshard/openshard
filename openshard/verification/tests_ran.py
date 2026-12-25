"""Did any test actually run? A test command that ran nothing exits 0 too.

``pytest`` with every test skipped, ``--collect-only``, ``go test`` on a
package with no tests and ``cargo test`` with everything ignored all exit 0.
Reading that as a pass would let a switched-off suite earn a verified
Receipt, so a run whose own summary shows no passing test is not a pass.

Only the runner's own summary line is read. Output with no summary this
module knows says nothing either way (``None``) and the exit code stands, so
an unfamiliar runner is never downgraded on a guess. Pure; never raises.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from openshard.verification.failed_tests import _ANSI

_MAX_CHARS = 400_000
# Line starts are ``^[^\S\n]*``: ``^\s*`` would scan a gap of blank lines again from each one.
_PYTEST_WORDS = "passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?|subtests passed"
_PYTEST = re.compile(
    rf"^(?:=+ )?(?P<body>\d+ (?:{_PYTEST_WORDS})(?:, \d+ (?:{_PYTEST_WORDS}))*) in [\d.]+s(?: \([^)\n]*\))?(?: =+)?\s*$",
    re.MULTILINE,
)
_PYTEST_COLLECTED = re.compile(r"^(?:=+ )?(?P<n>\d+)(?:/\d+)? tests? collected\b[^\n]* in [\d.]+s(?: =+)?\s*$", re.MULTILINE)
_PYTEST_NONE = re.compile(r"^(?:=+ )?no tests (?:ran|collected)[^\n]* in [\d.]+s(?: =+)?\s*$", re.MULTILINE)
_UNITTEST = re.compile(r"^Ran (?P<ran>\d+) tests? in [\d.]+s\s*\n(?P<verdict>OK|NO TESTS RAN)(?: \((?P<detail>[^)\n]*)\))?", re.MULTILINE)
_VITEST = re.compile(r"^[^\S\n]*Tests\s{2,}(?P<body>[^\n(]*\d+ (?:passed|failed|skipped|todo)[^\n(]*)\(\d+\)\s*$", re.MULTILINE)
_JEST = re.compile(r"^[^\S\n]*Tests:\s+(?P<body>[^\n]*\d+ total)\s*$", re.MULTILINE)
_JS_NONE = re.compile(r"^[^\S\n]*No test(?:s| files)? found, exiting with code 0", re.MULTILINE | re.IGNORECASE)
_MOCHA = re.compile(r"^[^\S\n]*(?P<n>\d+) (?P<word>passing|pending)\b", re.MULTILINE)
_NODE = re.compile(r"^(?:#|ℹ)\s*(?P<word>pass|skipped|todo)\s+(?P<n>\d+)\s*$", re.MULTILINE)
_CARGO = re.compile(r"^test result: ok\. (?P<passed>\d+) passed; \d+ failed; (?P<ignored>\d+) ignored", re.MULTILINE)
_GO = re.compile(r"^(?:ok|\?)\s+\S+\s+[^\n]*$", re.MULTILINE)
_GO_NOTHING = re.compile(r"\[no test(?:s to run| files)\]")
_COUNT = re.compile(r"(\d+) (subtests passed|[a-z]+)")


@dataclass(frozen=True)
class TestsRan:
    """Counts from the runners' summaries in one check's output."""

    __test__ = False  # not a test class, whatever pytest makes of its name

    passed: int = 0
    skipped: int = 0
    failed: int = 0


def _body(body: str) -> tuple[int, int, int]:
    counts: dict[str, int] = {}
    for n, word in _COUNT.findall(body):
        counts[word] = counts.get(word, 0) + int(n)
    passed = counts.get("passed", 0) + counts.get("xpassed", 0)
    skipped = sum(counts.get(w, 0) for w in ("skipped", "xfailed", "deselected", "todo"))
    return passed, skipped, sum(counts.get(w, 0) for w in ("failed", "error", "errors"))


def _unittest(match: re.Match[str]) -> tuple[int, int, int]:
    ran = int(match.group("ran"))
    not_passed = sum(int(n) for n in re.findall(r"(?:skipped|expected failures)=(\d+)", match.group("detail") or ""))
    return max(ran - not_passed, 0), not_passed, 0


def tests_ran(output: str | None) -> TestsRan | None:
    """What the summaries in *output* add up to, or ``None`` when there is no summary to read."""
    if not output:
        return None
    text = _ANSI.sub("", output if len(output) <= _MAX_CHARS else output[-_MAX_CHARS:]).replace("\r\n", "\n")
    found: list[tuple[int, int, int]] = []
    for pattern in (_PYTEST, _VITEST, _JEST):
        found += [_body(m.group("body")) for m in pattern.finditer(text)]
    found += [_unittest(m) for m in _UNITTEST.finditer(text)]
    found += [(int(m.group("passed")), int(m.group("ignored")), 0) for m in _CARGO.finditer(text)]
    # Collected but never run (``--collect-only``), or nothing found at all.
    found += [(0, 0, 0) for p in (_PYTEST_COLLECTED, _PYTEST_NONE, _JS_NONE) for _ in p.finditer(text)]
    for pattern, good in ((_MOCHA, "passing"), (_NODE, "pass")):
        words = [(m.group("word"), int(m.group("n"))) for m in pattern.finditer(text)]
        if words:
            found.append((sum(n for w, n in words if w == good), sum(n for w, n in words if w != good), 0))
    go = [m.group(0) for m in _GO.finditer(text)]
    if any(_GO_NOTHING.search(line) for line in go):
        found.append((sum(1 for line in go if not _GO_NOTHING.search(line)), 0, 0))
    if not found:
        return None
    return TestsRan(*(sum(column) for column in zip(*found, strict=True)))


def not_a_pass(output: str | None) -> str | None:
    """Why a test command that exited 0 is not a pass, or ``None`` when it is (or cannot be told)."""
    seen = tests_ran(output)
    if seen is None:
        return None
    if seen.failed:
        return f"{seen.failed} failed, but the command reported success"
    if seen.passed:
        return None
    if seen.skipped:
        return f"no test ran: {seen.skipped} skipped"
    return "no test ran"


__all__ = ["TestsRan", "not_a_pass", "tests_ran"]
