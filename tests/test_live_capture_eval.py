"""The live capture check must notice each way a Receipt can be wrong. No real agent runs here."""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "live_capture"))
import live_capture as live  # noqa: E402
import receipt_checks  # noqa: E402

PROMPT = "Fix calc.py"


def _events(said: str = "1 passed in 0.01s", cost: float = 0.01, scale: int = 1) -> list[dict[str, Any]]:
    used = {"inputTokens": 6 * scale, "outputTokens": 60 * scale, "cacheReadInputTokens": 600 * scale,
            "cacheCreationInputTokens": 6000 * scale}
    call = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "python -m pytest -q"}}
    return [
        {"type": "system", "subtype": "init", "plugins": [{"name": "openshard"}]},
        {"type": "assistant", "message": {"content": [call]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": said}]}},
        {"type": "result", "is_error": False, "session_id": "s1", "total_cost_usd": cost * scale,
         "modelUsage": {"claude-haiku-5-5": used}},
    ]


def _turn(said: str = "1 passed in 0.01s") -> receipt_checks.Turn:
    turn = receipt_checks.read_turn(_events(said), PROMPT, "haiku")
    turn.files = {"calc.py"}
    return turn


def _receipt(status: str = "passed") -> dict[str, Any]:
    return {
        "task": PROMPT, "execution_model": "claude-haiku-5-5", "files_detail": [{"path": "calc.py"}],
        "prompt_tokens": 6, "completion_tokens": 60, "cache_read_tokens": 600, "cache_creation_tokens": 6000,
        "estimated_cost": 0.0101, "verification_passed": status == "passed",
        "verification": {"checks": [{"status": status}]},
        "capture": {"agent": "claude_code", "session_id": "s1", "status": "turn_completed",
                    "completeness": {"status": "complete"}},
    }


def _wrong(receipt: dict[str, Any], turn: receipt_checks.Turn) -> list[str]:
    return [name for name, result in receipt_checks.check_receipt(receipt, turn).items() if result is False]


def test_a_right_receipt_passes_every_check():
    assert _wrong(_receipt(), _turn()) == []
    assert _wrong(_receipt("failed"), _turn("1 failed in 0.01s")) == []


@pytest.mark.parametrize("path,value,check", [
    (("capture", "agent"), "codex", "names the agent"),
    (("execution_model",), None, "names the model"),
    (("task",), "Something else", "names the request"),
    (("capture", "session_id"), "s2", "belongs to the session"),
    (("files_detail",), [], "lists the changed files"),
    (("cache_read_tokens",), 0, "counts every token"),
    (("estimated_cost",), None, "gives the cost"),
    (("estimated_cost",), 0.02, "gives the cost"),
    (("capture", "status"), "running", "says the turn ended"),
    (("capture", "completeness", "status"), "partial", "missed nothing"),
])
def test_each_wrong_field_fails_its_own_check(path, value, check):
    receipt = copy.deepcopy(_receipt())
    target = receipt
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert _wrong(receipt, _turn()) == [check]


def test_a_pass_that_never_happened_is_caught():
    assert _wrong(_receipt("passed"), _turn("1 failed in 0.01s")) == [
        "shows the failing tests", "claims no pass without one"]
    no_tests = _turn()
    no_tests.test_runs = []
    assert _wrong(_receipt("passed"), no_tests) == ["claims no pass without one"]


def test_a_missed_test_run_is_caught():
    receipt = _receipt()
    receipt.update(verification=None, verification_passed=None)
    assert _wrong(receipt, _turn()) == ["shows the passing tests"]


def test_a_second_message_is_judged_on_its_own_tokens_and_cost():
    # A resumed session reports a running total, not what the last message used.
    second = receipt_checks.read_turn(_events(scale=2), "Next", "haiku", previous=_turn())
    second.files = {"calc.py"}
    assert second.tokens == {"input": 6, "output": 60, "cache_read": 600, "cache_creation": 6000}
    assert _wrong(_receipt() | {"task": "Fix calc.py · turn 2"}, second) == []


def test_the_agent_under_test_gets_none_of_this_sessions_setup(monkeypatch, tmp_path):
    # Either of these made another Openshard do the recording, so the check passed with capture broken.
    monkeypatch.setenv("CLAUDE_CODE_SYNC_PLUGINS", "1")
    monkeypatch.setenv("OPENSHARD_CONNECTED_TOKEN", "secret")
    env = live._env(tmp_path)
    assert "CLAUDE_CODE_SYNC_PLUGINS" not in env
    assert {k for k in env if k.startswith("OPENSHARD_")} == {"OPENSHARD_HOME", "OPENSHARD_CAPTURE_PORT"}
    assert env["HOME"] == env["USERPROFILE"] == str(tmp_path / "home")
    assert _turn().plugins == {"openshard"}


@pytest.mark.parametrize("found,status", [([], "failed"), ([_receipt()], "passed")])
def test_a_missing_receipt_fails_the_case(monkeypatch, tmp_path, found, status):
    monkeypatch.setattr(live, "_workspace", lambda *a: tmp_path)
    monkeypatch.setattr(live, "_ask", lambda *a: _turn())
    monkeypatch.setattr(live, "_receipts", lambda *a: found)
    monkeypatch.setattr(live.subprocess, "run", lambda *a, **k: None)
    assert live.run_case("fix-a-bug", "haiku", tmp_path)["status"] == status


def test_an_agent_that_did_not_run_is_not_called_a_failure_of_the_receipt(monkeypatch, tmp_path):
    turn = _turn()
    turn.finished, turn.error = False, "Not signed in"
    monkeypatch.setattr(live, "_workspace", lambda *a: tmp_path)
    monkeypatch.setattr(live, "_ask", lambda *a: turn)
    monkeypatch.setattr(live.subprocess, "run", lambda *a, **k: None)
    row = live.run_case("fix-a-bug", "haiku", tmp_path)
    assert (row["status"], row["why"]) == ("no_run", "Not signed in")
