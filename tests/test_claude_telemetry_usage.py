"""A cloud Claude session that names no transcript is priced from Claude Code's own usage reports."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

import pytest

from openshard.adapters import claude_telemetry_usage as telemetry
from openshard.adapters.claude_hooks import handle_claude_hook
from openshard.history.store import load_history
from tests.capture_fixtures import SID, SID2, _free_port, _payload, _post, _Service

SECRET = "sam@example.com"
T0 = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENSHARD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _event(number: int, name: str, at: datetime | None = None, *, session: str = SID, **fields) -> dict:
    values = {"event.name": name, "event.sequence": number, "event.timestamp": _stamp(at or datetime.now(UTC)),
              "session.id": session, "user.email": SECRET, **fields}
    return {"attributes": [{"key": k, "value": {"intValue": v} if isinstance(v, int) else {"stringValue": v}}
                           for k, v in values.items()]}


def _request(number: int, at: datetime | None = None, **fields) -> dict:
    return _event(number, "api_request", at, **{
        "request_id": f"req_{number}", "model": "claude-opus-5-6", "query_source": "sdk", "speed": "normal",
        "input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_tokens": 1_000_000,
        "cache_creation_tokens": 200_000, "cache_creation_5m_tokens": 100_000, "cache_creation_1h_tokens": 100_000,
        **fields})


# 1M input at $4, 100k output at $20, 1M cached at $0.20, 100k cache writes at $5 and 100k at $8.
PRICE = 4 + 2 + 0.2 + 0.5 + 0.8


def _body(*events: dict) -> bytes:
    return json.dumps({"resourceLogs": [{"scopeLogs": [{"logRecords": list(events)}]}]}).encode()


def _keep(*events: dict) -> int:
    return telemetry.record(telemetry.decode_logs(_body(*events), "application/json"))


def _stopped(number: int, at: datetime | None = None) -> dict:
    return _event(number, "hook_execution_complete", at, hook_event="Stop")


def _hook(repo, event: str, **fields):
    doc = {"session_id": SID, "cwd": str(repo), "hook_event_name": event, "transcript_path": "", **fields}
    return handle_claude_hook(doc, env={"CLAUDE_PROJECT_DIR": str(repo)})


def _turn(repo, *events: dict) -> dict:
    _hook(repo, "SessionStart", source="startup", model="claude-opus-5-6")
    _hook(repo, "UserPromptSubmit", prompt="Add a file")
    _hook(repo, "PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={})
    _keep(*events)
    _hook(repo, "Stop")
    return load_history(repo / ".openshard" / "runs.jsonl", coerce=False)[-1]


def _later(seconds: float = 2) -> datetime:
    return datetime.now(UTC) + timedelta(seconds=seconds)


def test_a_turn_is_priced_from_the_reports(repo):
    entry = _turn(repo, _event(0, "user_prompt"), _request(1), _stopped(2, _later()))
    assert entry["estimated_cost"] == pytest.approx(PRICE)
    assert (entry["prompt_tokens"], entry["completion_tokens"]) == (1_000_000, 100_000)
    assert (entry["cache_read_tokens"], entry["cache_creation_tokens"]) == (1_000_000, 200_000)
    assert entry["capture"]["tokens_source"] == telemetry.SOURCE
    assert "tokens_incomplete_reason" not in entry["capture"]


def test_only_usage_is_written_down(tmp_path):
    _keep(_event(0, "user_prompt", prompt="my secret plan"), _request(1))
    path = telemetry.usage_path(SID)
    text = path.read_text(encoding="utf-8")
    assert "req_1" in text and SECRET not in text and "secret plan" not in text
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0


def test_the_same_delivery_twice_counts_once(repo):
    events = (_event(0, "user_prompt"), _request(1), _stopped(2, _later()))
    _keep(*events)
    entry = _turn(repo, *events)
    # The first copy was stamped before the turn opened or in its first second; its request id is the same.
    assert entry["prompt_tokens"] == 1_000_000
    assert "tokens_incomplete_reason" not in entry["capture"]


@pytest.mark.parametrize("events", [
    lambda: (_request(5), _stopped(6, _later())),  # the listener started late: 0 to 4 never arrived
    lambda: (_event(0, "user_prompt"), _request(3), _stopped(4, _later())),  # a delivery went missing
    lambda: (_event(0, "user_prompt"), _request(1)),  # nothing says the turn's last request is here
])
def test_a_missing_report_means_no_price(repo, events):
    entry = _turn(repo, *events())
    assert entry["prompt_tokens"] == 1_000_000  # a lower bound
    assert entry["capture"]["tokens_incomplete_reason"] == telemetry.REASON_INCOMPLETE
    assert "some usage reports did not arrive" in entry["summary"]
    assert "estimated_cost" not in entry


def _whole(since: float, until: float, stop: float) -> bool:
    at = [T0 + timedelta(seconds=s) for s in (since, until, stop)]
    return telemetry._whole(telemetry.usage_path(SID), at[0], at[1], {"last_stop_at": _stamp(at[2])})


def test_a_gap_only_spoils_the_turns_it_touches():
    _keep(_event(7, "user_prompt", T0), _request(8, T0 + timedelta(seconds=5)), _stopped(9, T0 + timedelta(seconds=10)))
    _keep(_request(10, T0 + timedelta(seconds=25)), _stopped(11, T0 + timedelta(seconds=30)))
    _keep(_request(15, T0 + timedelta(seconds=45)), _stopped(16, T0 + timedelta(seconds=50)))
    assert not _whole(-5, 11, 10)  # 0 to 6 were sent before the listener was up
    assert _whole(20, 31, 30)
    assert not _whole(40, 51, 50)  # 12 to 14 are missing


def test_claude_code_starting_again_is_not_a_gap():
    _keep(_event(0, "user_prompt", T0), _stopped(1, T0 + timedelta(seconds=5)))
    _keep(_event(0, "user_prompt", T0 + timedelta(seconds=20)), _stopped(1, T0 + timedelta(seconds=25)))
    assert _whole(20, 26, 25)


def test_fast_mode_and_unsplit_cache_writes_are_not_priced(repo):
    split = {"cache_creation_5m_tokens": 0, "cache_creation_1h_tokens": 0}
    entry = _turn(repo, _event(0, "user_prompt"), _request(1, **split), _stopped(2, _later()))
    assert "estimated_cost" not in entry
    assert telemetry._usage_line({"speed": "fast"}, "x")["message"]["usage"]["speed"] == "fast"


def test_a_session_id_is_never_a_path():
    assert telemetry.usage_path("../../etc/passwd") is None
    assert _keep(_event(0, "api_request", session="../x")) == 0


@pytest.mark.parametrize("env", [
    {}, {"CLAUDE_CODE_REMOTE": "false"}, {"CLAUDE_CODE_REMOTE": "true", telemetry.PORT_ENV: "0"},
])
def test_nothing_listens_off_a_cloud_machine_or_when_turned_off(env):
    assert telemetry.listen(env, threading.Event()) is None


def _send(port: int, body: bytes, path: str = "/v1/logs", **headers: str) -> int:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method="POST",
                                     headers={"Content-Type": "application/json", **headers})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=5) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:
        return error.code


def test_the_service_waits_for_the_last_request_after_a_stop(repo, capture_env, monkeypatch):
    monkeypatch.setattr(telemetry, "STOP_HOLD_SECONDS", 1.5)
    port = _free_port()
    running = _Service({**capture_env, "CLAUDE_CODE_REMOTE": "true", telemetry.PORT_ENV: str(port)})
    try:
        for event, fields in (("SessionStart", {"source": "startup"}), ("UserPromptSubmit", {"prompt": "Add a file"}),
                              ("PostToolUse", {"tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": {}})):
            assert _post(running.port, _payload(event, repo, transcript_path="", **fields), project_dir=str(repo))
        assert _listening(port)
        assert _send(port, _body(_event(0, "user_prompt"), _event(0, "user_prompt", session=SID2))) == 200
        assert _send(port, b"{}", Origin="https://example.com") == 403
        assert _send(port, b"not json") == 400
        assert _send(port, b"{}", path="/v1/metrics") == 200
        assert _post(running.port, _payload("Stop", repo, transcript_path=""), project_dir=str(repo))
        assert _send(port, _body(_request(1), _stopped(2))) == 200  # sent up to 5 seconds after the Stop
        assert running.server.recorder.wait_idle(20)
    finally:
        running.stop()
    entry = load_history(repo / ".openshard" / "runs.jsonl", coerce=False)[-1]
    assert entry["estimated_cost"] == pytest.approx(PRICE)


def test_a_port_that_is_still_taken_is_tried_again(monkeypatch):
    monkeypatch.setattr(telemetry, "_BIND_RETRY_SECONDS", 0.05)
    port, stop = _free_port(), threading.Event()
    env = {"CLAUDE_CODE_REMOTE": "true", telemetry.PORT_ENV: str(port)}
    first = telemetry._Listener(port, env)  # the service being replaced
    thread = telemetry.listen(env, stop)
    try:
        first.server_close()
        assert _listening(port)
    finally:
        stop.set()
        thread.join(10)
    assert not thread.is_alive()


def _listening(port: int) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            return _send(port, b"{}", path="/v1/metrics") == 200
        except OSError:
            time.sleep(0.05)
    return False
