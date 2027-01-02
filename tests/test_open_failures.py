"""A failed check is settled by that check passing on the same commit, never by a later run of another one."""

from __future__ import annotations

import subprocess

import pytest
from click.testing import CliRunner

from openshard.cli.main import cli
from openshard.history.verification_truth import interpret_evidence
from tests.test_typed_verify_tests import _commit, _record, _state, _verify
from tests.test_typed_verify_tests import repo as repo  # the fixture

SHA, OTHER = "a" * 40, "b" * 40


def _run(*checks: tuple[str, str], sha: str | None = SHA) -> dict:
    failed = sum(status == "failed" for _, status in checks)
    return {"kind": "post_session_verification", "created_at": "2027-01-01T10:00:00Z", "tests_compared": True, "verification": {
        "version": 1, "status": "failed" if failed else "passed", "source": "directly_observed",
        "observation_mode": "openshard_executed", "checks_attempted": len(checks), "checks_passed": len(checks) - failed,
        "checks_failed": failed, "artifact_sha": sha, "complete": True,
        "checks": [{"name": n, "kind": "test", "status": s, "exit_code": int(s == "failed")} for n, s in checks],
    }}


def _after(*runs: dict) -> str:
    return interpret_evidence(None, post_session_verification={"evidence": list(runs)}).state


TESTS_FAILED, LINT = _run(("pytest tests/a.py", "failed")), _run(("ruff check .", "passed"))


@pytest.mark.parametrize(("runs", "state"), [
    pytest.param([TESTS_FAILED, LINT], "verified_failed", id="only-another-check-passed"),
    pytest.param([TESTS_FAILED, LINT, LINT], "verified_failed", id="however-often"),
    pytest.param([TESTS_FAILED, _run(("pytest tests/b.py", "passed"))], "verified_failed", id="other-tests-passed"),
    pytest.param([TESTS_FAILED, LINT, _run(("pytest tests/a.py", "passed"))], "verified_passed", id="same-check-passed"),
    pytest.param([TESTS_FAILED, _run(("python -m pytest -q", "passed"))], "verified_passed", id="full-run-passed"),
    pytest.param([_run(("pytest", "failed")), _run(("pytest tests/a.py", "passed"))], "verified_failed", id="only-part-passed"),
    pytest.param([_run(("pytest", "failed"), ("mypy .", "failed")), _run(("pytest", "passed"))], "verified_failed", id="one-of-two-passed"),
    pytest.param([_run(("pytest", "failed"), ("mypy .", "failed")), _run(("pytest", "passed")), _run(("mypy .", "passed"))],
                 "verified_passed", id="each-passed-in-turn"),
    pytest.param([TESTS_FAILED, _run(("ruff check .", "passed"), sha=OTHER)], "verified_passed", id="a-new-commit"),
    pytest.param([_run(("pytest", "failed"), sha=None), LINT], "verified_passed", id="failure-on-no-known-commit"),
])
def test_a_later_pass_settles_only_the_checks_it_ran(runs, state):
    assert _after(*runs) == state


def test_a_failure_known_only_by_its_count_is_settled_by_a_whole_pass():
    failed = _run(("pytest", "failed"))
    failed["verification"]["checks"] = []
    assert _after(failed, LINT) == "verified_passed"


def test_typing_verify_with_only_a_lint_check_configured_keeps_the_failure(repo):
    base = _commit(repo, "def total(n):\n    return n * 10\n", "from shop import total\n\n\ndef test_it():\n    assert total(1) == 10\n")
    sha = _commit(repo, "def total(n):\n    return n\n", "from shop import total\n\n\ndef test_it():\n    assert total(1) == 10\n")
    entry = _record(repo, base, [sha])
    _verify("--commit", sha)
    assert _state(repo, entry) == "verified_failed"
    (repo / ".openshard" / "config.yml").write_text("verification_commands:\n  - python -m compileall -q shop.py\n", encoding="utf-8")
    assert subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout == ""
    result = CliRunner().invoke(cli, ["verify", "--strict"])
    assert result.exit_code == 2, result.output
    assert _state(repo, entry) == "verified_failed"
