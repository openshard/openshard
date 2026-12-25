"""A Receipt never says tests passed when none ran: version, help and list commands, and empty runs."""

import pytest

from openshard.adapters.claude_hook_checks import hook_verification, record_checks
from openshard.adapters.claude_hooks import extract_hook_payload, reduce_hook_payload
from openshard.verification import check_command as cc


@pytest.mark.parametrize("command", [
    "python -m pytest --version", "pytest -V", "pytest --help", "pytest --collect-only -q", "pytest --co tests",
    "ruff --version", "ruff version", "ruff check --help", "mypy --version 2>&1", "mypy -V", "npx vitest --version",
    "npx vitest list", "jest --version", "jest --listTests", "tsc --version", "npx tsc -v", "tsc --showConfig",
    "eslint -v", "cargo test --help", "cargo test --no-run", "cargo nextest list", "go test -list . ./...",
    "make -n test", "npm test -- --help", "pnpm exec jest --version", "playwright test --list",
    "bash -lc 'pytest --version'",
])
def test_a_command_that_only_prints_is_no_check(command):
    assert cc.classify_check_commands(command) == []


@pytest.mark.parametrize("command,kind", [
    ("pytest -v", "test"), ("python -m pytest -v -n 4", "test"), ("ctest -V", "test"), ("go test -v ./...", "test"),
    ("npm run build -- --version 1.2", "build"), ("ruff check .", "lint"), ("npx vitest run", "test"),
    ("tsc --noEmit", "typecheck"), ("pytest tests/version", "test"),
])
def test_a_command_that_runs_the_tool_still_is(command, kind):
    assert [c.kind for c in cc.classify_check_commands(command)] == [kind]


def test_a_version_check_beside_a_real_run_leaves_only_the_run():
    (check,) = cc.classify_check_commands("pytest --version && pytest -q")
    assert check.segment == "pytest -q"


def _verification(tmp_path, command, stdout):
    data = {"hook_event_name": "PostToolUse", "session_id": "s-1", "cwd": str(tmp_path), "tool_name": "Bash",
            "tool_input": {"command": command}, "tool_response": {"stdout": stdout, "stderr": "", "interrupted": False}}
    reduced = reduce_hook_payload(extract_hook_payload(data), tmp_path)
    buf: dict = {}
    record_checks(buf, reduced, "Bash", "passed", "2026-12-25T00:00:00Z")
    return hook_verification(buf, lost=False)


@pytest.mark.parametrize("command,stdout", [
    ("pytest -q", "5 skipped in 0.20s\n"),
    ('pytest -q; echo "exit $?"', "5 skipped in 0.20s\nexit 0\n"),
    ("pytest -q | tail -3", "5 skipped in 0.20s\n"),
    ("npx vitest run --passWithNoTests", "No test files found, exiting with code 0\n"),
    ("go test ./...", "?   \texample.com/a\t[no test files]\n"),
    ("cargo test", "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n"),
])
def test_a_run_in_which_no_test_ran_is_not_a_pass(tmp_path, command, stdout):
    block = _verification(tmp_path, command, stdout)
    assert block["status"] == "unknown"
    assert "hollow_pass" in block["incomplete_reasons"]
    assert "no test passed" in block["reason"] and "another program" not in block["reason"]


@pytest.mark.parametrize("command,stdout", [
    ("pytest -q", "3 passed, 1 skipped in 0.20s\n"), ("npm test", "all good\n"), ("ruff check .", "All checks passed!\n"),
])
def test_a_real_or_unread_run_still_passes(tmp_path, command, stdout):
    assert _verification(tmp_path, command, stdout)["status"] == "passed"
