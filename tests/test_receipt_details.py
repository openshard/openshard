"""Details a Receipt used to lose: each tool call, the ``auto`` mode, the pull request in a cloud session, and guards."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import jsonschema
import pytest

from openshard.adapters import claude_turn_receipts, github_rest
from openshard.adapters.claude_hooks import handle_claude_hook
from openshard.adapters.command_target import command_target
from openshard.history import task_edges, tool_calls
from openshard.history.verification import VerificationCheck, _parse_check
from openshard.sync import client, envelope, evidence, transport
from openshard.sync.transport import SendResult
from tests.capture_fixtures import _lines
from tests.test_task_context_capture import SID1, _claude_docs

SCHEMA = json.loads((Path(__file__).parent / "fixtures/platform/receipt-sync-envelope.v1.json").read_text("utf-8"))
SHA = "a" * 40
URL = "https://github.com/acme/app/pull/7"
SECRET = "hunter2-do-not-send"


def _capture(repo: Path, hook: str = "PostToolUse", **extra) -> dict:
    """One Claude session: a prompt, a shell call holding a secret, a file read, and the end."""
    start, prompt, stop, end = _claude_docs(repo, SID1)
    shell = {**stop, "hook_event_name": hook, "tool_name": "Bash",
             "tool_input": {"command": f'cd "{repo}" && git status {SECRET}'}, "tool_response": {"stdout": SECRET}}
    read = {**shell, "hook_event_name": "PostToolUse", "tool_name": "Read", "tool_input": {"file_path": str(repo / "README.md")}}
    for doc in (start, prompt, shell, read, stop, end):
        assert handle_claude_hook({**doc, **extra}, env={"CLAUDE_PROJECT_DIR": str(repo)}).action != "error"
    return _lines(repo)[0]


def _event(n: int = 0, **metadata) -> dict:
    target = metadata.pop("target", "src/a.py")
    status = metadata.pop("status", "unknown")
    return {"event_type": "tool.invoked", "source": "claude_code_hooks", "occurred_at": f"2026-12-25T10:00:{n % 60:02d}Z",
            "target": target, "status": status, "metadata": {"hook": "PostToolUse", "tool": "Edit", **metadata}}


def _entry(events: list[dict], **capture) -> dict:
    return {"capture": {"tool_call_count": len(events), **capture}, "events": events}


# --- the shell target -----------------------------------------------------


@pytest.mark.parametrize(("command", "target"), [
    ("git push origin main", "git push"),
    ("cd /work/app && git commit -m x", "git commit"),
    ('cd "/work/my app"; npm test', "npm test"),
    (f"TOKEN={SECRET} curl https://x.example", "curl"),
    (f"git {SECRET}", "git"),
    ("cd /work/app", "cd"),
    ("/usr/bin/env python x.py", None),
    ("", None),
])
def test_a_shell_target_is_the_program_and_never_an_argument(command, target):
    assert command_target(command) == target


# --- one line per tool call -----------------------------------------------


def test_a_captured_session_sends_each_call_in_the_platform_contract(repo: Path):
    entry = _capture(repo, permission_mode="auto")
    doc = envelope.build_envelope(entry, 0, core_version="0.0.0")
    jsonschema.validate(doc, SCHEMA)
    block = doc["receipt"]["tool_calls"]
    shell = next(c for c in block["calls"] if c["kind"] == "shell" and c["target"] == "git status")
    assert shell["ended_at"] and shell["started_at"] is None and shell["duration_ms"] is None
    assert block["not_recorded"]["started_at"] == "agent_reports_completion_only"
    assert block["total"] == entry["capture"]["tool_call_count"] and sum(block["by_kind"].values()) <= block["total"]
    assert block["unlisted_by_kind"] == {"read": 1} and block["listed"] == block["total"] - 1
    assert doc["receipt"]["runtime_configuration"]["permission_mode"] == "auto"
    text = json.dumps(doc)
    assert SECRET not in text and str(repo) not in text


def test_an_agent_that_reports_durations_gets_start_times():
    block = tool_calls.tool_calls_block(_entry([_event(5, duration_ms=1500)]))
    assert block["calls"][0]["started_at"] == "2026-12-25T10:00:03.500Z"
    assert block["timing_source"] == "agent_reported" and block["not_recorded"] == {}


@pytest.mark.parametrize("event", ["PostToolUse", "PostToolUseFailure"])
def test_claude_codes_own_duration_and_subagent_reach_the_receipt(repo: Path, event: str):
    entry = _capture(repo, duration_ms=1026, agent_id="aee2a8ad14c3f5a26", hook=event)
    doc = envelope.build_envelope(entry, 0, core_version="0.0.0")
    jsonschema.validate(doc, SCHEMA)
    block = doc["receipt"]["tool_calls"]
    call = next(c for c in block["calls"] if c["kind"] == "shell")
    assert (call["duration_ms"], call["subagent"]) == (1026, "aee2a8ad14c3f5a26")
    assert call["started_at"] < call["ended_at"]
    assert block["timing_source"] == "agent_reported" and block["not_recorded"] == {}


@pytest.mark.parametrize("bad", [-1, True, "900", None, float("inf"), float("nan"), 10**12])
def test_a_malformed_duration_or_subagent_is_left_out(bad: object):
    assert task_edges.claude_tool_attrs("PostToolUse", {"duration_ms": bad, "agent_id": "a b/../c"}) == {}


def test_calls_past_the_cap_are_counted_and_not_listed():
    block = tool_calls.tool_calls_block(_entry([_event(n) for n in range(230)], tool_call_count=300, tool_failure_count=4))
    assert (block["listed"], block["total"], block["truncated"]) == (200, 300, True)
    assert block["by_status"] == {"ok": 200, "failed": 4, "unknown": 96}


@pytest.mark.parametrize("target", ["/home/me/x.py", "C:\\x.py", "~/x.py", "../x.py", "a\nb", "x" * 201])
def test_a_target_outside_the_repository_is_left_out(target):
    assert tool_calls.tool_calls_block(_entry([_event(target=target)]))["calls"][0]["target"] is None


def test_a_search_names_no_query():
    block = tool_calls.tool_calls_block(_entry([_event(tool="Grep", target=SECRET), _event(tool="mcp__linear__list", target=SECRET)]))
    assert [(c["kind"], c["target"]) for c in block["calls"]] == [("search", None), ("mcp", "linear/list")]


@pytest.mark.parametrize("entry", [None, {}, {"events": [_event()]}, _entry([]), _entry([{"event_type": "file.changed"}])])
def test_no_recorded_call_is_no_block_never_zero(entry):
    assert tool_calls.tool_calls_block(entry) is None


def test_a_call_list_that_would_make_the_receipt_too_big_is_left_out(repo: Path, monkeypatch):
    entry = _capture(repo)
    assert "tool_calls" in envelope.receipt_payload(entry, 0)
    monkeypatch.setattr(envelope, "MAX_RECEIPT_BYTES", 10)
    assert "tool_calls" not in envelope.receipt_payload(entry, 0)


# --- a Platform that predates a detail --------------------------------------


def _refusal(path: str, message: str) -> SendResult:
    return SendResult(transport.KIND_REJECTED, 400, "invalid_payload", [{"path": path, "message": message}])


def test_an_older_platform_still_gets_the_receipt_and_the_effort():
    doc = {"receipt": {"title": "t", "tool_calls": {"calls": []},
                       "runtime_configuration": {"effort": "high", "permission_mode": "auto", "permission_modes_seen": ["auto"]}}}
    sender = transport.RecordingPlatformTransport([
        _refusal("receipt.runtime_configuration.permission_mode", "Invalid option"), SendResult(transport.KIND_CREATED, 201)])
    result = client._resend_without_unknown_blocks(sender, doc, _refusal("receipt", 'Unrecognized key: "tool_calls"'))
    assert result.kind == transport.KIND_CREATED
    assert doc["receipt"] == {"title": "t", "runtime_configuration": {"effort": "high"}}


# --- the pull request ---------------------------------------------------------


class _Gh:
    """``gh`` as a cloud session has it: GraphQL commands refused, REST served."""

    def __init__(self, rest: object):
        self.rest, self.calls = rest, []

    def __call__(self, argv, **_):
        self.calls.append(argv[1:])
        if argv[1] == "api":
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.rest), "")
        return subprocess.CompletedProcess(argv, 1, "", "HTTP 403")


@pytest.fixture
def gh(monkeypatch):
    def install(rest: object) -> _Gh:
        fake = _Gh(rest)
        monkeypatch.setattr(github_rest.shutil, "which", lambda _name: "gh")
        monkeypatch.setattr(github_rest.subprocess, "run", fake)
        monkeypatch.setattr(github_rest, "run_git", lambda *_a, **_k: "https://github.com/acme/app.git\n")
        return fake
    return install


def test_the_pull_request_is_found_over_rest_when_graphql_is_refused(gh, tmp_path):
    fake = gh([{"number": 7, "html_url": URL, "head": {"sha": SHA}}])
    assert github_rest.gh_pull_request(tmp_path, "feat/x", {SHA}) == {
        "url": URL, "number": 7, "head": SHA, "source": "gh_observed"}
    assert fake.calls[-1][-1] == "repos/acme/app/pulls?head=acme:feat%2Fx&state=all&per_page=5"


def test_a_pull_request_on_another_commit_is_not_this_sessions(gh, tmp_path):
    gh([{"number": 7, "html_url": URL, "head": {"sha": "b" * 40}}])
    assert github_rest.gh_pull_request(tmp_path, "feat/x", {SHA}) is None


@pytest.mark.parametrize(("row", "state"), [
    ({"state": "open", "merged_at": None}, "OPEN"), ({"state": "closed", "merged_at": None}, "CLOSED"),
    ({"state": "closed", "merged_at": "2026-12-25T10:00:00Z"}, "MERGED"), ({"message": "Not Found"}, None),
])
def test_the_pull_requests_state_falls_back_to_rest(gh, tmp_path, row, state):
    gh(row)
    assert claude_turn_receipts.pr_state(URL, tmp_path) == state


# --- guards ---------------------------------------------------------------------


def test_a_guards_label_survives_being_read_back_and_nothing_else_does():
    check = VerificationCheck(name="guard rounding", status="passed", kind="test", origin="guard")
    assert _parse_check(check.to_dict()).origin == "guard"
    assert "origin" not in VerificationCheck(name="pytest", status="passed", kind="test").to_dict()
    assert _parse_check({**check.to_dict(), "origin": SECRET}).origin is None


def test_the_label_is_removed_for_a_platform_that_predates_it():
    doc = {"evidence": [{"verification": {"checks": [{"name": "a", "origin": "guard"}, {"name": "b"}]}}]}
    assert evidence.drop_check_origins(doc) is True
    assert doc["evidence"][0]["verification"]["checks"] == [{"name": "a"}, {"name": "b"}]
    assert evidence.drop_check_origins(doc) is False
