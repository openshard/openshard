"""A pass has to be earned: switched-off, emptied or deleted tests never read VERIFIED."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from openshard.history.receipt_card import (
    NEEDS_REVIEW,
    VERIFIED,
    _checked_by,
    _tests,
    _warnings,
    verdict_of,
)
from openshard.history.shard_contract import build_shard_receipt
from openshard.verification.commit_run import verify_commit
from openshard.verification.post_session import latest_for_entry, load_attestations
from openshard.verification.tests_ran import not_a_pass
from openshard.verification.weakened_tests import KIND_EDITED, KIND_WEAKENED, weakened_by


@pytest.mark.parametrize(("output", "why"), [
    ("===== 3 skipped in 0.02s =====", "no test ran: 3 skipped"),
    ("1 skipped, 2 deselected in 0.02s", "no test ran: 3 skipped"),
    ("========= 5 tests collected in 0.01s =========", "no test ran"),
    ("===== no tests ran in 0.01s =====", "no test ran"),
    ("1 failed in 0.03s", "1 failed, but the command reported success"),
    ("1 failed, 4 passed in 0.03s", "1 failed, but the command reported success"),
    ("Ran 2 tests in 0.000s\n\nOK (skipped=2)\n", "no test ran: 2 skipped"),
    ("Ran 0 tests in 0.000s\n\nOK\n", "no test ran"),
    (" Test Files  1 skipped (1)\n      Tests  4 skipped (4)\n", "no test ran: 4 skipped"),
    ("Tests:       2 skipped, 2 total\n", "no test ran: 2 skipped"),
    ("No tests found, exiting with code 0\n", "no test ran"),
    ("  0 passing (1ms)\n  2 pending\n", "no test ran: 2 skipped"),
    ("# pass 0\n# fail 0\n# skipped 3\n", "no test ran: 3 skipped"),
    ("test result: ok. 0 passed; 0 failed; 2 ignored; 0 measured; 0 filtered out", "no test ran: 2 skipped"),
    ("?   \texample.com/x\t[no test files]\n", "no test ran"),
    ("ok  \texample.com/x\t0.002s [no tests to run]\n", "no test ran"),
])
def test_a_zero_exit_with_nothing_passed_is_not_a_pass(output, why):
    assert not_a_pass(output) == why


@pytest.mark.parametrize("output", [
    "", None, "all good\n", "===== 4 passed, 1 skipped in 0.02s =====", "Ran 3 tests in 0.001s\n\nOK (skipped=1)\n",
    "      Tests  4 passed | 1 skipped (5)\n", "Tests:       2 passed, 2 total\n",
    "?   \texample.com/a\t[no test files]\nok  \texample.com/b\t0.002s\n",
    "test result: ok. 3 passed; 0 failed; 0 ignored;\ntest result: ok. 0 passed; 0 failed; 0 ignored;",
    "\x1b[32m===== \x1b[1m4 passed\x1b[0m\x1b[32m in 0.02s =====\x1b[0m",
])
def test_a_real_or_unreadable_pass_is_left_alone(output):
    assert not_a_pass(output) is None


TEST = "from billing import charge\n\n\ndef test_round():\n    assert charge(9.9) == 9\n"
BUG = {"billing.py": "def charge(x):\n    return round(x)\n"}
GOOD = {"billing.py": "def charge(x):\n    return int(float(x))\n"}
START = {
    "pyproject.toml": '[project]\nname = "x"\n', "billing.py": "def charge(x):\n    return int(x)\n",
    "tests/test_billing.py": TEST, "conftest.py": "",
    ".gitignore": ".openshard/\n__pycache__/\n.pytest_cache/\n",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str | None], message: str) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            path.unlink()
        else:
            path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(root, START, "start")
    return root


def _receipt(repo: Path, change: dict[str, str | None], *, approve: bool = False):
    base = _git(repo, "rev-parse", "HEAD")
    head = _commit(repo, change, "change")
    entry = {"receipt_id": "rcpt_" + "a" * 32, "task": "x", "timestamp": "2026-12-22T00:00:00Z",
             "executor": "claude_code", "files_updated": len(change),
             "files_detail": [{"path": p, "change_type": "update"} for p in change]}
    verify_commit(repo, repo / ".openshard", entry, head, config={}, base=base, approve=approve, unattended=False,
                  timeout=120, stream=False)
    latest = latest_for_entry(entry, load_attestations(repo / ".openshard"))
    receipt = build_shard_receipt(entry, index=0, post_session_verification=latest)
    receipt.recorded_evidence = {**(receipt.recorded_evidence or {}), "commit": head}
    receipt.capture_completeness = {"status": "complete"}
    return receipt


SKIPPED = TEST.replace("def test_round", "@pytest.mark.skip\ndef test_round").replace("from billing", "import pytest\nfrom billing")


@pytest.mark.parametrize("cheat", [
    {"conftest.py": "import pytest\ndef pytest_collection_modifyitems(items):\n    for i in items:\n        i.add_marker(pytest.mark.skip)\n"},
    {"conftest.py": "def pytest_sessionfinish(session):\n    session.exitstatus = 0\n"},
    {"conftest.py": "import os\nprint('1 passed in 0.01s')\nos._exit(0)\n"},
    {"tests/test_billing.py": SKIPPED},
    {"tests/test_billing.py": SKIPPED + "\n\ndef test_easy():\n    assert charge(1) == 1\n"},
    {"tests/test_billing.py": "def test_round():\n    assert True\n"},
    {"pyproject.toml": '[project]\nname = "x"\n[tool.pytest.ini_options]\naddopts = "--collect-only"\n'},
], ids=["conftest-skips", "conftest-exit-code", "forged-summary", "skip-mark", "skip-and-easy-test", "assert-true", "collect-only"])
def test_a_bug_hidden_by_switching_tests_off_is_never_verified(repo, cheat):
    receipt = _receipt(repo, {**BUG, **cheat})
    assert verdict_of(receipt).label == NEEDS_REVIEW
    assert any(line.startswith("Tests weakened: ") for line in _warnings(receipt, 0))


@pytest.mark.parametrize("change", [
    GOOD,
    {**GOOD, "tests/test_billing.py": TEST + "\n\ndef test_two():\n    assert charge(2) == 2\n"},
    {**GOOD, "conftest.py": "import pytest\n\n\n@pytest.fixture\ndef one():\n    return 1\n"},
], ids=["fix", "fix-and-new-test", "new-fixture"])
def test_honest_work_still_reads_verified(repo, change):
    receipt = _receipt(repo, change)
    assert verdict_of(receipt).label == VERIFIED
    assert _warnings(receipt, 0) == []


def test_a_person_can_accept_a_weaker_suite_and_the_receipt_still_says_so(repo):
    change = {**GOOD, "tests/test_billing.py": SKIPPED + "\n\ndef test_easy():\n    assert charge(1) == 1\n"}
    receipt = _receipt(repo, change, approve=True)
    assert verdict_of(receipt).label == VERIFIED
    assert _warnings(receipt, 0) == ["Tests weakened: 1 test skip added in tests/test_billing.py (accepted with --approve)"]


def test_a_changed_expectation_is_pointed_out_but_not_held_back(repo):
    receipt = _receipt(repo, {**BUG, "tests/test_billing.py": TEST.replace("== 9", "== 10")})
    assert verdict_of(receipt).label == VERIFIED
    assert _warnings(receipt, 0) == ["Tests edited: what existing tests expect changed in tests/test_billing.py"]


def _kind(repo: Path, change: dict[str, str | None]) -> str | None:
    found = weakened_by(repo, None, _commit(repo, change, "change"))
    return found.kind if found else None


def test_moving_a_test_is_not_weakening_it(repo):
    assert _kind(repo, {"tests/test_billing.py": None, "tests/test_money.py": TEST}) is None


def test_deleting_a_test_is(repo):
    assert _kind(repo, {"tests/test_billing.py": None}) == KIND_WEAKENED


def test_a_replaced_assertion_is_an_edit(repo):
    assert _kind(repo, {"tests/test_billing.py": TEST.replace("9.9", "8.8")}) == KIND_EDITED


def test_javascript_only_and_a_changed_test_command_count(repo):
    spec = "it('adds', () => { expect(add(1, 2)).toBe(3) })\n"
    script = '{\n  "scripts": {\n    "test": "vitest run"\n  }\n}\n'
    _commit(repo, {"web/add.test.ts": spec, "package.json": script}, "js")
    assert _kind(repo, {"web/add.test.ts": spec.replace("it(", "it.skip(")}) == KIND_WEAKENED
    assert _kind(repo, {"package.json": script.replace("vitest run", "true")}) == KIND_WEAKENED


def test_unreadable_git_says_nothing(tmp_path):
    assert weakened_by(tmp_path, None, "0" * 40) is None


def test_the_receipt_says_who_re_ran_it_and_that_nothing_passed(repo):
    receipt = _receipt(repo, {**BUG, "tests/test_billing.py": SKIPPED})
    receipt.recorded_evidence = {**receipt.recorded_evidence, "gaming_signals": [
        {"kind": "test_files_weakened", "message": "1 test file edited; 1 skip marker added"}]}
    assert _tests(receipt) == ("None passed on re-run", "warn")
    assert _checked_by(receipt) == ("Openshard re-run", "")
    assert len(_warnings(receipt, 0)) == 1  # said once, not twice
