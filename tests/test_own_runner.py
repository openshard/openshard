"""A project's own test script is a test: a bug hidden from it is caught, and a skipped comparison is said."""

from __future__ import annotations

import sys

import pytest

from openshard.history.receipt_card import NEEDS_REVIEW, VERIFIED, _warnings, verdict_of
from openshard.history.shard_contract import build_shard_receipt
from openshard.verification.commit_run import verify_commit
from openshard.verification.own_runner import is_own_runner, without_new_files
from openshard.verification.post_session import _kind_for, latest_for_entry, load_attestations
from tests.test_hollow_pass import BUG, GOOD, START, TEST, _commit, _git, repo  # noqa: F401

FILE = "tests/test_billing.py"
WRONG = TEST.replace("== 9", "== 10")
# Takes dotted labels, as Django's own runner does, and fails on one it can't find.
RUNNER = ("import importlib, pathlib, sys\nhere = pathlib.Path(__file__).parent\nsys.path[:0] = [str(here), str(here.parent)]\n"
          "for label in sys.argv[1:] or ['test_billing']:\n    m = importlib.import_module(label)\n"
          "    [getattr(m, n)() for n in dir(m) if n.startswith('test_')]\n")


def _verify(repo, change, command, extra=None):  # noqa: F811
    base = _commit(repo, {"tests/runtests.py": RUNNER, "ci.py": RUNNER.replace(".parent\n", ".parent / 'tests'\n"), **(extra or {})}, "runner")
    head = _commit(repo, change, "change")
    entry = {"receipt_id": "rcpt_" + "a" * 32, "task": "x", "timestamp": "2026-12-22T00:00:00Z", "executor": "claude_code",
             "git_head_commit_hash": head, "session_commits": {"source": "git_observed", "shas": [head], "truncated": False, "result": head}}
    run = verify_commit(repo, repo / ".openshard", entry, head, config={"verification_commands": [command]}, base=base, approve=True,
                        unattended=False, timeout=120, stream=False)
    built = build_shard_receipt(entry, index=0, post_session_verification=latest_for_entry(entry, load_attestations(repo / ".openshard", entry)))
    built.recorded_evidence = {**(built.recorded_evidence or {}), "commit": head}
    built.capture_completeness = {"status": "complete"}
    return run.attestation, built


@pytest.mark.parametrize("argv", [
    ["./tests/runtests.py", "--parallel", "1"], ["python", "tests/runtests.py"], ["bin/test", "-C"], ["bash", "run-tests.sh"],
    ["./run_tests.sh"], ["python3.12", "test.py"], ["scripts\\test.cmd"],
])
def test_a_projects_own_runner_is_a_test(argv):
    assert is_own_runner(argv) and _kind_for(argv) == "test"


@pytest.mark.parametrize("argv", [
    [], ["test", "-f", "x"], ["python"], ["python", "-c", "test"], ["./deploy.sh"], ["python", "tests/latest.py"], ["./tests/data.json"], ["make", "lint"],
])
def test_another_command_is_not(argv):
    assert not is_own_runner(argv) and _kind_for(argv) != "test"


def test_names_of_new_test_files_are_left_out():
    old, new = ["tests/admin/test_a.py", "tests/runtests.py"], ["tests/admin/test_new.py", "tests/fresh/tests.py"]
    run = ["./tests/runtests.py", "--parallel", "1"]
    assert without_new_files([*run, "admin.test_a", "admin.test_new", "fresh"], old, new) == [*run, "admin.test_a"]
    assert without_new_files([*run, "admin"], old, new) == [*run, "admin"]
    assert without_new_files(run, old, new) == run
    assert without_new_files(["python", "tests/runtests.py", "admin.test_new"], old, new) is None


@pytest.mark.parametrize("command", [[sys.executable, "tests/runtests.py"], [sys.executable, "tests/runtests.py", "test_billing", "test_new"]],
                         ids=["whole suite", "named, one of them new"])
def test_a_bug_hidden_from_the_projects_own_runner_is_held(repo, command):  # noqa: F811
    attestation, receipt = _verify(repo, {**BUG, FILE: WRONG, "tests/test_new.py": "def test_one():\n    pass\n"}, command)
    assert attestation["original_tests"]["status"] == "failed"
    assert verdict_of(receipt).label == NEEDS_REVIEW


def test_an_honest_change_with_a_new_test_stays_verified(repo):  # noqa: F811
    attestation, receipt = _verify(repo, {**GOOD, FILE: TEST.replace("== 9", "== 9.0"), "tests/test_new.py": TEST},
                                   [sys.executable, "tests/runtests.py", "test_billing", "test_new"])
    assert attestation["original_tests"]["status"] == "passed"
    assert verdict_of(receipt).label == VERIFIED and "not run" not in verdict_of(receipt).reason


def test_a_command_that_may_be_the_tests_says_the_question_was_not_asked(repo):  # noqa: F811
    attestation, receipt = _verify(repo, {**BUG, FILE: WRONG}, [sys.executable, "ci.py"])
    assert attestation["original_tests"]["status"] == "not_run"
    assert attestation["verification"]["reason"].endswith("The original tests could not be run on this change.")
    assert verdict_of(receipt).reason.endswith("· original tests not run")
    assert "The original tests could not be run on this change" in _warnings(receipt, 0)


def test_a_generated_module_is_there_for_the_originals_and_a_secret_is_not(repo):  # noqa: F811
    needs = "import pathlib\nimport _version\n" + TEST + "    assert not (pathlib.Path('.env').exists() and pathlib.Path('.git').is_file())\n"
    ignored = {".gitignore": START[".gitignore"] + "_version.py\n.env\n", FILE: needs}
    (repo / "_version.py").write_text("version = '1'\n")
    (repo / ".env").write_text("KEY=x\n")
    attestation, _ = _verify(repo, {**BUG, FILE: needs.replace("== 9", "== 10")}, [sys.executable, "-m", "pytest", "-q", FILE], ignored)
    assert attestation["original_tests"]["status"] == "failed"
    assert _git(repo, "status", "--porcelain") == ""
