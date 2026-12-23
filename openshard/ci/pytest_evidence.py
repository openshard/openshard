"""Require a real passing call in Core's Cloud Receipts pytest job.

Loaded only with -p. The controller sees xdist reports too. Workers may
legitimately receive no tests, so only the controller decides the exit code.
"""

from __future__ import annotations

from typing import Any

import pytest


class _Calls:
    passed = False

    def pytest_runtest_logreport(self, report: Any) -> None:
        if report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
            self.passed = True

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: Any, exitstatus: int) -> None:
        if exitstatus == 0 and not self.passed:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            terminal = session.config.pluginmanager.get_plugin("terminalreporter")
            if terminal:
                terminal.write_line("No test call passed. CI evidence requires at least one passing test.")


def pytest_configure(config: Any) -> None:
    if not hasattr(config, "workerinput"):
        config.pluginmanager.register(_Calls())
