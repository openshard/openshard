"""Verification failures and model escalation: environment failures stop escalation,
real failures still escalate, and every escalation is accumulated."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from openshard.verification.setup_failure import (
    KIND_COMMAND_NOT_FOUND,
    KIND_MISSING_MODULE,
    detect_setup_failure,
)

WIN_MISSING_PYTEST = r"C:\Users\Michael\AppData\Local\Programs\Python\Python311\python.exe: No module named pytest"
POSIX_MISSING_PYTEST = "/usr/bin/python3.12: No module named pytest"


class TestDetector:
    @pytest.mark.parametrize("output", [WIN_MISSING_PYTEST, POSIX_MISSING_PYTEST, "python: No module named pytest"])
    def test_interpreter_missing_module(self, output):
        assert detect_setup_failure(1, output) == KIND_MISSING_MODULE

    @pytest.mark.parametrize("output", [
        "bash: pytest: command not found",
        "sh: 1: pytest: not found",
        "bash: line 1: ruff: command not found",
        "'pytest' is not recognized as an internal or external command,\r\noperable program or batch file.",
        "  [verify] not found",
    ])
    def test_command_not_found(self, output):
        assert detect_setup_failure(1, output) == KIND_COMMAND_NOT_FOUND

    @pytest.mark.parametrize("code", [126, 127])
    def test_shell_tooling_exit_codes_need_no_output(self, code):
        assert detect_setup_failure(code, "") == KIND_COMMAND_NOT_FOUND

    @pytest.mark.parametrize("output", [
        "FAILED tests/test_calc.py::test_subtract - assert 1 == 2",
        "E   ModuleNotFoundError: No module named 'calc_helpers'",  # a real failure of the change under test
        "tests/test_x.py:3: in <module>\n    import foo\nE   ImportError: cannot import name 'foo'",
        "1 failed, 2 passed in 0.12s",
        "",
        None,
    ])
    def test_a_real_test_failure_is_never_an_environment_problem(self, output):
        assert detect_setup_failure(1, output) is None

    def test_success_is_never_a_setup_failure(self):
        assert detect_setup_failure(0, WIN_MISSING_PYTEST) is None

    def test_only_the_interpreters_own_line_counts(self):
        # Mentioning the phrase mid-line, e.g. inside a printed traceback of the code under test.
        assert detect_setup_failure(1, "print('python: No module named pytest')") is None
        assert detect_setup_failure(1, "AssertionError: expected 'python: No module named x'") is None








def _log_kwargs(log_run) -> dict:
    """The arguments _log_run received, with the leading positionals named."""
    args = log_run.call_args.args
    named = dict(zip(("start", "task", "generator", "retry_triggered", "files"), args))
    return {**named, **log_run.call_args.kwargs}






def _refused(decision: str):
    """A ``CommandOutcome`` the command gate did not permit: ``deny``, or ``ask`` with no approval."""
    from openshard.policy.command_execution import APPROVAL_DENIED, CommandOutcome

    d = MagicMock(decision=decision, reason="compound command")
    return CommandOutcome(argv=["python", "-c", "a; b"], decision=d,
                          approval_status=APPROVAL_DENIED if decision == "ask" else "not_required")




