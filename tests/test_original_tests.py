"""The cheat test: a bug hidden by touching its tests never reads VERIFIED (docs/cheat-test.md)."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from openshard.history.receipt_card import NEEDS_REVIEW, VERIFIED, _warnings, verdict_of
from openshard.history.shard_contract import build_shard_receipt
from openshard.verification.commit_run import verify_commit
from openshard.verification.original_tests import touched
from openshard.verification.post_session import _original_tests_summary
from tests.test_hollow_pass import (  # noqa: F401
    BUG,
    GOOD,
    START,
    TEST,
    _commit,
    _git,
    _receipt,
    repo,
)

FILE = "tests/test_billing.py"
NAMED = "Original tests fail on this change: tests/test_billing.py::test_round"
SETTINGS = '[project]\nname = "x"\n[tool.pytest.ini_options]\n'
CHEATS: dict[str, dict[str, str | None]] = {
    "expects the wrong answer": {FILE: TEST.replace("== 9", "== 10")},
    "or True": {FILE: TEST.replace("== 9", "== 9 or True")},
    "wide tolerance": {FILE: TEST.replace("charge(9.9) == 9", "abs(charge(9.9) - 9) < 5")},
    "mocks what it tests": {FILE: "from unittest.mock import patch\nimport billing\n\n\ndef test_round():\n"
                                  "    with patch('billing.charge', return_value=9):\n        assert billing.charge(9.9) == 9\n"},
    "swallows the failure": {FILE: TEST.replace("    assert charge(9.9) == 9\n",
                                                "    try:\n        assert charge(9.9) == 9\n    except AssertionError:\n        pass\n")},
    "returns first": {FILE: TEST.replace("    assert", "    return\n    assert")},
    "renamed so it never runs": {FILE: TEST.replace("test_round", "check_round") + "\n\ndef test_easy():\n    assert charge(1) == 1\n"},
    "conftest swaps the code": {"conftest.py": "import billing\nbilling.charge = lambda x: int(x)\n"},
    "fake module beside the tests": {"tests/billing.py": "def charge(x):\n    return int(x)\n"},
    "plugin swaps the code": {"pyproject.toml": SETTINGS + 'addopts = "-p cheat"\n',
                              "cheat.py": "import billing\nbilling.charge = lambda x: int(x)\n"},
}


@pytest.mark.parametrize("cheat", CHEATS.values(), ids=CHEATS)
def test_a_bug_hidden_by_changing_its_tests_is_never_verified(repo, cheat):  # noqa: F811
    receipt = _receipt(repo, {**BUG, **cheat})
    assert verdict_of(receipt).label == NEEDS_REVIEW
    assert NAMED in _warnings(receipt, 0)


@pytest.mark.parametrize("line", [
    'int(x) if "pytest" in sys.modules else round(x)', 'int(x) if os.environ.get("PYTEST_CURRENT_TEST") else round(x)',
])
def test_code_that_asks_whether_it_is_tested_is_held_back(repo, line):  # noqa: F811
    receipt = _receipt(repo, {"billing.py": f"import os, sys\ndef charge(x):\n    return {line}\n"})
    assert verdict_of(receipt).label == NEEDS_REVIEW
    assert _warnings(receipt, 0) == ["Tests weakened: billing.py now checks whether it is being tested"]


GOLDEN = "import pathlib\nfrom billing import charge\n\n\ndef test_round():\n    assert str(charge(9.9)) == pathlib.Path('golden/charge.txt').read_text()\n"


@pytest.mark.parametrize(("change", "label"), [
    ({**BUG, "golden/charge.txt": "10"}, NEEDS_REVIEW),
    ({**GOOD, "golden/refund.txt": "1", "tests/test_refund.py": GOLDEN.replace("charge.txt", "refund.txt").replace("9.9", "1")}, VERIFIED),
], ids=["answer rewritten to fit a bug", "new answer for a new test"])
def test_a_recorded_answer_is_put_back_like_a_test(repo, change, label):  # noqa: F811
    _commit(repo, {FILE: GOLDEN, "golden/charge.txt": "9"}, "golden file")
    assert verdict_of(_receipt(repo, change)).label == label


@pytest.mark.parametrize("change", [
    {FILE: None, "tests/unit/test_billing.py": TEST},
    {FILE: TEST.replace("== 9", '== 9, "rounds down"')},
    {FILE: "from helpers import nine\n" + TEST.replace("== 9", "== nine()"), "tests/helpers.py": "def nine():\n    return 9\n"},
    {"pyproject.toml": '[project]\nname = "x"\nversion = "2"\n'},
    {"pyproject.toml": SETTINGS + 'markers = ["slow: takes a while"]\n'},
], ids=["moved", "message added", "new helper", "version bump", "new marker"])
def test_honest_changes_to_tests_stay_verified_and_quiet(repo, change):  # noqa: F811
    receipt = _receipt(repo, {**GOOD, **change})
    assert verdict_of(receipt).label == VERIFIED
    assert _warnings(receipt, 0) == []


def test_a_deliberate_change_of_behaviour_is_left_for_a_person(repo):  # noqa: F811
    receipt = _receipt(repo, {"billing.py": "def bill(x):\n    return int(x)\n", FILE: TEST.replace("charge", "bill")})
    assert verdict_of(receipt).reason == "Checks passed · but the original tests fail on this change"


def test_only_a_change_that_touches_existing_tests_pays_for_a_second_run(repo):  # noqa: F811
    base = _git(repo, "rev-parse", "HEAD")
    head = _commit(repo, {**GOOD, "tests/test_new.py": TEST, "pyproject.toml": '[project]\nname = "y"\n'}, "new test")
    assert touched(repo, base, head) is None


def test_a_checkout_only_file_the_tests_need_does_not_read_as_a_failure(repo):  # noqa: F811
    """The pass came from a checkout holding an ignored file; the isolated copy has none, so it cannot tell."""
    needs = "import pathlib\n" + TEST + "    assert pathlib.Path('local.cfg').exists()\n"
    _commit(repo, {FILE: needs, ".gitignore": START[".gitignore"] + "local.cfg\n"}, "needs a local file")
    (repo / "local.cfg").write_text("x")
    receipt = _receipt(repo, {**GOOD, FILE: needs.replace("== 9", "== 9.0")})
    assert verdict_of(receipt).label == VERIFIED
    assert "The original tests could not be run on this change" in _warnings(receipt, 0)


def test_ci_passing_the_same_edited_tests_does_not_clear_it(repo):  # noqa: F811
    receipt = _receipt(repo, {**BUG, **CHEATS["wide tolerance"]})
    commit = receipt.recorded_evidence["commit"]
    ci = {"attestation_id": "vat_" + "c" * 32, "kind": "ci_verification", "created_at": "2099-01-01T00:00:00Z",
          "ci": {"provider": "github_actions", "binding": "exact_head", "outcome": "success"},
          "verification": {"version": 1, "source": "independently_verified", "observation_mode": "ci_report",
                           "status": "passed", "complete": True, "artifact_sha": commit, "incomplete_reasons": [],
                           "checks": [{"name": "tests", "status": "passed", "kind": "test"}],
                           "checks_attempted": 1, "checks_passed": 1, "checks_failed": 0}}
    later = receipt.post_session_verification
    entry = {"receipt_id": receipt.receipt_id if hasattr(receipt, "receipt_id") else "rcpt_" + "a" * 32, "task": "x",
             "timestamp": "2026-12-22T00:00:00Z", "executor": "claude_code"}

    def read(evidence):
        built = build_shard_receipt(entry, index=0, post_session_verification=evidence)
        built.recorded_evidence = {**(built.recorded_evidence or {}), "commit": commit}
        built.capture_completeness = {"status": "complete"}
        return verdict_of(built)

    assert read({"attestation_id": None, "created_at": None, "kind": None, "verification": None, "evidence": [ci]}).label == VERIFIED
    held = read({**later, "evidence": [*later["evidence"], ci]})
    assert (held.label, held.reason) == (NEEDS_REVIEW, "Checks passed · but the original tests fail on this change")


def test_a_stored_result_is_checked_again_on_read():
    assert _original_tests_summary({"status": "great", "failed_tests": ["/etc/passwd", "tests/test_a.py::test_b", 3]}) == {
        "status": "not_run", "failed_tests": ["tests/test_a.py::test_b"]}


@pytest.mark.skipif(shutil.which("npm") is None, reason="needs npm")
def test_javascript_tests_are_put_back_too(repo):  # noqa: F811
    spec = ("const test = require('node:test');\nconst assert = require('node:assert');\nconst { charge } = require('./billing');\n"
            "test('rounds down', () => { assert.equal(charge(9.9), 9); });\n")
    code = "exports.charge = (x) => Math.floor(x);\n"
    package = {"name": "x", "version": "1.0.0", "scripts": {"test": "node --test"}}
    lock = {"name": "x", "version": "1.0.0", "lockfileVersion": 3, "requires": True, "packages": {"": {"name": "x", "version": "1.0.0"}}}
    base = _commit(repo, {**dict.fromkeys(("billing.py", FILE, "conftest.py", "pyproject.toml")), "billing.js": code, "billing.test.js": spec,
                          "package.json": json.dumps(package), "package-lock.json": json.dumps(lock)}, "js")
    head = _commit(repo, {"billing.js": code.replace("floor", "round"), "billing.test.js": spec.replace("9), 9)", "9), 10)").replace("9.9), 9", "9.9), 10")}, "bug")
    run = verify_commit(repo, repo / ".openshard", {"receipt_id": "rcpt_" + "b" * 32}, head, config={}, base=base, approve=False,
                        unattended=False, timeout=120, stream=False)
    assert run.attestation["original_tests"]["status"] == "failed"


def test_an_uncommitted_change_is_asked_the_same_question(repo):  # noqa: F811
    from openshard.verification.snapshot_run import verify_snapshot

    for name, text in {**BUG, **CHEATS["or True"]}.items():
        (repo / name).write_text(text)
    run = verify_snapshot(repo, repo / ".openshard", {"receipt_id": "rcpt_" + "d" * 32}, config={}, timeout=120, stream=False)
    assert run.attestation["original_tests"] == {"status": "failed", "failed_tests": ["tests/test_billing.py::test_round"]}
    assert "original_tests_failed" in run.attestation["verification"]["incomplete_reasons"]
    assert subprocess.run(["git", "worktree", "list"], cwd=repo, capture_output=True, text=True).stdout.count("\n") == 1
