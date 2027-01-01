"""Goose, Deep Agents Code, Pi and Devin capture, Grok Build's token file, and the Cursor name change.

The Goose, Deep Agents Code and Pi documents below are cut down from what the
real programs (1.64.0, 0.1.88, 1.12.0) sent in a session that wrote a file, ran
a passing test and ran a failing command. The Devin ones follow its
documentation, not a live hook trace. Factory Droid's and Muse Code's are
from the real 1.42.0 and 1.5.5.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

import jsonschema
import pytest
from click.testing import CliRunner

from openshard.adapters import agent_setup, session_usage
from openshard.adapters import claude_capture_client as client
from openshard.adapters import more_agent_hooks_install as install
from openshard.adapters.claude_code_import import _list_untracked_files
from openshard.adapters.claude_hooks import _transcript_cost, handle_hook
from openshard.adapters.more_agent_hooks import (
    extract_deep_agents_payload,
    extract_droid_payload,
    extract_muse_code_payload,
)
from openshard.cli.main import cli
from openshard.history.shard import derive_shard_identity
from openshard.sync.envelope import build_envelope
from tests.capture_fixtures import _make_repo

SECRET = "sk-proj-SECRETSECRET12345678901234567890abcdef"
CHECK = "python3 -m pytest -q hello.py"
AGENTS = ("goose", "deep_agents", "pi", "devin", "droid", "muse_code")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(tmp_path / "goose"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    return _make_repo(tmp_path / "a repo")


def _records(repo: Path) -> list[dict]:
    path = repo / ".openshard" / "runs.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _goose(repo: Path, failing_check: bool = False) -> list[dict]:
    base = {"session_id": "20261230_1", "working_dir": str(repo)}

    def ran(command: str, code: int) -> dict:
        return {**base, "event": "PostToolUseFailure" if code else "PostToolUse", "tool_name": "shell",
                "tool_input": {"command": command}, "error": f"boom {SECRET}",
                "tool_output": {"content": [{"type": "text", "text": SECRET}], "isError": bool(code),
                                "structuredContent": {"stdout": SECRET, "stderr": "", "exit_code": code}}}

    return [
        {**base, "event": "SessionStart", "matcher_context": None},
        {**base, "event": "UserPromptSubmit", "message": f"add hello.py key={SECRET}"},
        {**base, "event": "PostToolUse", "tool_name": "write", "tool_input": {"path": "hello.py", "content": SECRET},
         "tool_output": {"resultType": "complete", "isError": False}},
        ran(CHECK, 1 if failing_check else 0), ran("ls /nope", 2),
        {**base, "event": "Stop", "last_assistant_message": SECRET},
        {"event": "SessionEnd", "session_id": "20261230_1", "cwd": str(repo)},
    ]


def _claude_shaped(repo: Path, *, sid: str, shell: str, write: str, response) -> list[dict]:
    base = {"session_id": sid, "cwd": str(repo)}
    return [
        {**base, "hook_event_name": "SessionStart", "source": "startup", "model": "fake-1"},
        {**base, "hook_event_name": "UserPromptSubmit", "prompt": f"add hello.py key={SECRET}"},
        {**base, "hook_event_name": "PostToolUse", "tool_name": write, "tool_response": response(0),
         "tool_input": {"file_path": str(repo / "hello.py"), "content": SECRET}},
        {**base, "hook_event_name": "PostToolUse", "tool_name": shell, "tool_input": {"command": CHECK},
         "tool_response": response(0)},
        {**base, "hook_event_name": "PostToolUseFailure", "tool_name": shell, "tool_input": {"command": "ls /nope"},
         "tool_response": response(2)},
        {**base, "hook_event_name": "Stop"},
        {**base, "hook_event_name": "SessionEnd", "reason": "exit"},
    ]


def _pi(repo: Path) -> list[dict]:
    base = {"session_id": "01a2c4e1-ae7b-78b3-a0f3-b51aab4db3e0", "cwd": str(repo), "model": "fake-1", "provider": "fake"}
    usage = {"input": 60, "output": 10, "cache_read": 40, "cache_write": 0, "cost": 0.0001}
    return [
        {**base, "event": "SessionStart", "source": "startup"},
        {**base, "event": "UserPromptSubmit", "prompt": f"add hello.py key={SECRET}", "while_busy": False},
        {**base, "event": "Usage", "message_key": "1-1", "usage": usage},
        {**base, "event": "PostToolUse", "tool_name": "write", "tool_input": {"path": "hello.py"}},
        {**base, "event": "Usage", "message_key": "2-2", "usage": usage},
        {**base, "event": "Usage", "message_key": "2-2", "usage": usage},  # the same reply, delivered twice
        {**base, "event": "PostToolUse", "tool_name": "bash", "tool_input": {"command": CHECK}, "exit_code": 0},
        {**base, "event": "PostToolUseFailure", "tool_name": "bash", "tool_input": {"command": "ls /nope"}, "exit_code": 2},
        {**base, "event": "Stop"}, {**base, "event": "SessionEnd", "reason": "quit"},
    ]


DROID_ID = "451a1e1a-d6ac-4ef9-bf85-6e17fa490270"


def _droid(repo: Path) -> list[dict]:
    """As the capture command sends them: the failing command comes from the transcript."""
    base = {"session_id": DROID_ID, "cwd": str(repo), "permission_mode": "auto-medium"}
    return [
        {**base, "hook_event_name": "SessionStart", "source": "startup"},
        {**base, "hook_event_name": "UserPromptSubmit", "prompt": f"add hello.py key={SECRET}"},
        {**base, "hook_event_name": "PostToolUse", "tool_name": "Create",
         "tool_input": {"file_path": str(repo / "hello.py"), "content": SECRET}, "tool_response": '{"success":true}'},
        {**base, "hook_event_name": "PostToolUse", "tool_name": "Execute", "tool_input": {"command": CHECK},
         "tool_response": f"{SECRET}\n[Process exited with code 0]"},
        {**base, "hook_event_name": "PostToolUseFailure", "tool_name": "Execute", "tool_input": {"command": "ls /nope"},
         "exit_code": 2},
        {**base, "hook_event_name": "Stop", "session_kind": "user"},
        {**base, "hook_event_name": "SessionEnd", "reason": "other"},
    ]


def _muse(repo: Path) -> list[dict]:
    more = {"turn_id": "t1", "transcript_path": None, "model": "muse-1", "model_provider": "meta"}
    documents = [{**d, **more} for d in _claude_shaped(
        repo, sid="01a0ae0d-1cdf-7221-b5e5-96159c9a1ec0", shell="bash", write="write_file",
        response=lambda code: json.dumps({"exit_code": code, "output": SECRET}))]
    for d in documents:
        if d["hook_event_name"] == "PostToolUseFailure":
            d["error"] = d.pop("tool_response")  # a failed command's result comes under this name
        elif d.get("tool_name") == "write_file":
            path = d["tool_input"].pop("file_path")
            d["tool_input"]["path"], d["tool_response"] = path, {"filePath": path, "structuredPatch": []}
    reply = {**documents[0], "hook_event_name": "PostLLMCall", "request_id": "r1", "attempt": 1, "status": "completed",
             "output_text_preview": SECRET,
             "usage": {"input_tokens": 100, "output_tokens": 10, "cached_tokens": 40, "cache_write_tokens": 0,
                       "cache_read_tokens": 40, "reasoning_tokens": 0}}
    return [*documents[:3], reply, reply, *documents[3:]]  # the same reply, delivered twice


def _droid_log(home: Path, *entries: dict, usage: dict | None = None) -> Path:
    path = home / ".factory" / "sessions" / "-a-repo" / f"{DROID_ID}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"type": "message", "timestamp": "2026-12-30T11:45:00.086Z", "message": m}) + "\n"
                            for m in entries), encoding="utf-8")
    if usage is not None:
        path.with_suffix(".settings.json").write_text(json.dumps({"tokenUsage": {"byModel": usage}}), encoding="utf-8")
    return path


def _call(call_id: str, command: str) -> dict:
    return {"role": "assistant", "content": [{"type": "tool_use", "id": call_id, "name": "Execute", "input": {"command": command}}]}


def _said(call_id: str, text: str, error: bool = True) -> dict:
    return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call_id, "is_error": error, "content": text}]}


def _ran_hook(event: str) -> dict:
    return {"role": "user", "content": [], "hookEventName": event}


def _documents(agent: str, repo: Path) -> list[dict]:
    if agent == "goose":
        return _goose(repo)
    if agent == "pi":
        return _pi(repo)
    if agent == "deep_agents":
        return _claude_shaped(repo, sid="dc-1", shell="Bash", write="Write", response=lambda code: {
            "status": "error" if code else "success", "content": SECRET, "artifact": {"exit_code": code}})
    if agent == "droid":
        return _droid(repo)
    if agent == "muse_code":
        return _muse(repo)
    documents = _claude_shaped(repo, sid="devin-1", shell="exec", write="write",
                               response=lambda code: {"success": code == 0, "output": SECRET, "error": None})
    documents[4]["hook_event_name"] = "PostToolUse"
    documents[4]["tool_input"] = {"command": "pytest -q test_other.py"}
    return documents


def _drive(agent: str, repo: Path, documents: list[dict]) -> dict:
    for number, document in enumerate(documents):
        if number == 2:
            (repo / "hello.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
        handle_hook(document, env={}, agent=agent)
    records = _records(repo)
    assert records, "no Receipt was recorded"
    return records[-1]


@pytest.mark.parametrize("agent", AGENTS)
def test_a_session_becomes_one_receipt_under_the_agents_own_name(agent, repo):
    record = _drive(agent, repo, _documents(agent, repo))
    label = agent_setup.agent_label(agent)
    assert derive_shard_identity(record)[0] == f"{label} (external)"
    assert record["capture"]["agent"] == agent
    assert len({r.get("shard_id") for r in _records(repo)}) == 1
    assert "hello.py" in json.dumps(record)
    stored = json.dumps(_records(repo))
    assert SECRET not in stored and SECRET[:20] not in stored


@pytest.mark.parametrize(("agent", "outcome"), [
    ("goose", "passed"), ("deep_agents", "passed"), ("pi", "passed"), ("devin", "unknown"),
    ("droid", "passed"), ("muse_code", "passed"),
])
def test_a_check_is_the_agents_word_and_only_with_an_exit_code(agent, outcome, repo):
    record = _drive(agent, repo, _documents(agent, repo))
    checks = [e for e in record["events"] if str(e.get("event_type", "")).startswith("verification.") or
              "pytest" in json.dumps(e)]
    assert checks, "the test run was not recorded"
    verification = json.dumps(record.get("verification") or record.get("capture"))
    assert ("passed" in json.dumps(checks)) is (outcome == "passed"), checks
    assert "independent" not in verification.lower() or "agent" in verification.lower()


@pytest.mark.parametrize("success", [False, None, 0, "false"])
def test_devin_tool_failure_is_not_a_test_exit_code(repo, success):
    docs = _documents("devin", repo)[:-1]  # Cloud stops at Stop, without SessionEnd.
    docs[4]["tool_response"]["success"] = success
    record = _drive("devin", repo, docs)
    capture = record["capture"]
    assert capture["session_end_observed"] is False
    assert capture["tool_failure_count"] == (1 if success is False else 0)
    assert capture["command_failure_count"] == 0
    calls = [e for e in record["events"] if e["action"].startswith("exec:")]
    assert [e["status"] for e in calls] == ["unknown", "failed" if success is False else "unknown"]
    assert all(e["metadata"]["hook"] == "PostToolUse" for e in calls)
    checks = record["verification"]["checks"]
    assert [(c["status"], c["exit_code"]) for c in checks] == [("unknown", None)] * 2
    assert SECRET not in json.dumps(record)


def test_goose_session_that_ends_is_recorded_as_ended(repo):
    capture = _drive("goose", repo, _goose(repo))["capture"]
    assert (capture["status"], capture["session_end_observed"]) == ("ended", True)


def test_goose_sub_agent_is_named_by_its_task(repo):
    documents = _goose(repo)
    documents[1]["message"] = "Subagent ID: 20261230_3\n\nadd a sorting function"
    assert _drive("goose", repo, documents)["task"].startswith("add a sorting function")


def test_goose_names_the_sub_agent_it_delegated_to(repo):
    """The result as Goose 1.64.0 sends it. The sub-agent's own Receipt holds its work, so nothing is repeated here."""
    from openshard.history.task_edges import task_edge_lines, task_edges_block
    from openshard.sync.envelope import subagents_block

    documents = _goose(repo)
    documents.insert(3, {
        "session_id": "20261230_1", "working_dir": str(repo), "event": "PostToolUse", "tool_name": "delegate",
        "tool_input": {"instructions": SECRET},
        "tool_output": {"content": [{"type": "text", "text": SECRET}], "isError": False,
                        "_meta": {"subagent_session_id": "20261230_2", "foreground_subagent": True}}})
    record = _drive("goose", repo, documents)
    capture = record["capture"]
    assert [e["agent_id"] for e in capture["subagent_edges"]] == ["20261230_2"]
    assert capture["subagents"]["started"] == 1
    agent = subagents_block(capture)["agents"][0]
    assert (agent["parent_agent"], agent["result"], agent["result_reason"]) == ("lead", "unknown", "see_its_own_receipt")
    assert (agent["tokens"], agent["cost_usd"], agent["cost_not_recorded_reason"]) == (None, None, "see_its_own_receipt")
    schema = json.loads((Path(__file__).parent / "fixtures/platform/receipt-sync-envelope.v1.json").read_text())
    jsonschema.validate(subagents_block(capture), schema["properties"]["receipt"]["properties"]["subagents"])
    assert "see its own receipt" in " ".join(v for _, v in task_edge_lines(task_edges_block(record))).lower()
    assert SECRET not in json.dumps(record)


def test_goose_says_a_check_failed(repo):
    record = _drive("goose", repo, _goose(repo, failing_check=True))
    assert any("pytest" in json.dumps(e) and "failed" in json.dumps(e) for e in record["events"])



def test_pi_tokens_and_price_are_counted_once_per_reply(repo):
    text = json.dumps(_drive("pi", repo, _pi(repo)))
    record = json.loads(text)
    assert _number(record, "input_tokens", "prompt_tokens") in (120, 200)
    assert _number(record, "output_tokens", "completion_tokens") == 20
    assert _number(record, "estimated_cost", "cost_usd") == pytest.approx(0.0002)


@pytest.mark.parametrize("agent", AGENTS)
def test_the_hosted_app_accepts_the_receipt_with_its_usage(agent, repo, tmp_path):
    """The Platform refuses unknown fields and would lose the whole Receipt."""
    if agent == "goose":
        _goose_db([(int(time.time()) + 5, "fake-1", 100, 10, 40, None, 0.001)], tmp_path / "goose")
    _drive(agent, repo, _documents(agent, repo))
    schema = json.loads((Path(__file__).parent / "fixtures/platform/receipt-sync-envelope.v1.json").read_text("utf-8"))
    records = _records(repo)
    envelope = build_envelope(records[-1], len(records) - 1, core_version="0.0.0-test")
    jsonschema.validate(envelope, schema)
    assert SECRET not in json.dumps(envelope)
    expected = {"goose": (60, 10, 0.001), "pi": (120, 20, 0.0002), "muse_code": (60, 10, None)}.get(agent, (None, None, None))
    sent = envelope["receipt"]
    assert (sent.get("tokens_input"), sent.get("tokens_output"), sent.get("cost_usd")) == expected


def _number(record: object, *names: str) -> float | None:
    """The first number stored under one of *names*, wherever the record keeps it."""
    if isinstance(record, dict):
        for name in names:
            if isinstance(record.get(name), (int, float)) and not isinstance(record.get(name), bool):
                return record[name]
        record = list(record.values())
    if isinstance(record, list):
        for value in record:
            if (found := _number(value, *names)) is not None:
                return found
    return None


def _goose_db(rows: list[tuple], root: Path) -> None:
    path = root / "data" / "sessions" / "sessions.db"
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sessions (id TEXT, provider_name TEXT)")
        db.execute("CREATE TABLE usage_ledger (id INTEGER PRIMARY KEY, session_id TEXT, created_timestamp INTEGER, "
                   "model TEXT, input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, "
                   "cache_write_tokens INTEGER, cost REAL)")
        db.execute("INSERT INTO sessions VALUES ('20261230_1', 'openai')")
        db.executemany("INSERT INTO usage_ledger (session_id, created_timestamp, model, input_tokens, output_tokens, "
                       "cache_read_tokens, cache_write_tokens, cost) VALUES ('20261230_1',?,?,?,?,?,?,?)", rows)


def _buffer(started: float, **more) -> dict:
    return {"session_id": "20261230_1", "started_at": datetime.fromtimestamp(started, UTC).isoformat(), **more}


def test_goose_usage_counts_this_receipts_calls_only(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(tmp_path))
    _goose_db([(900, "m", 500, 50, 0, 0, 1.0), (1000, "m", 100, 10, 40, None, 0.25), (1005, "m", 101, 10, 40, None, 0.25)],
              tmp_path)
    usage = session_usage.read_session_usage("goose", _buffer(1000.9))  # Goose stores whole seconds
    assert usage["totals"]["input"] == 121 and usage["totals"]["output"] == 20 and usage["totals"]["cache_read"] == 80
    assert usage["reported_usd"] == 0.5 and usage["provider"] == "openai"


def test_goose_price_is_blank_when_goose_priced_only_some_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(tmp_path))
    _goose_db([(1000, "m", 100, 10, 0, 0, 0.25), (1001, "m", 100, 10, 0, 0, None)], tmp_path)
    assert "reported_usd" not in session_usage.read_session_usage("goose", _buffer(1000))


def test_goose_usage_is_unknown_without_its_database(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOSE_PATH_ROOT", str(tmp_path))
    assert session_usage.read_session_usage("goose", _buffer(1000)) is None


def test_goose_tokens_reach_the_receipt(repo, tmp_path):
    now = int(time.time()) + 5
    _goose_db([(now, "fake-1", 100, 10, 40, None, None)], tmp_path / "goose")
    record = _drive("goose", repo, _goose(repo))
    assert _number(record, "output_tokens", "completion_tokens") == 10
    assert not _number(record, "estimated_cost", "cost_usd")


def test_every_hook_reply_is_empty_and_the_folder_is_filled_in(repo, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(client, "_run_hook_raw", lambda raw, env, **kw: seen.append(json.loads(raw)) or "forwarded")
    monkeypatch.chdir(repo)
    stream = io.BytesIO(json.dumps({"event": "SessionEnd", "session_id": "s"}).encode())
    assert client.run_observing_hook("goose", stream, env={}) == ("forwarded", "{}")
    stream = io.BytesIO(json.dumps({"hook_event_name": "Stop", "session_id": "s"}).encode())
    client.run_observing_hook("devin", stream, env={"DEVIN_PROJECT_DIR": "/work/x"})
    assert Path(seen[0]["cwd"]).resolve() == repo.resolve() and seen[1]["cwd"] == "/work/x"


def test_grok_builds_copy_of_a_cursor_hook_is_ignored_only_when_its_own_hooks_record(repo):
    env = {"GROK_HOOK_EVENT": "stop", "GROK_WORKSPACE_ROOT": str(repo)}
    raw = json.dumps({"conversation_id": "c", "cursor_version": "1.0.0"}).encode()
    assert client._another_agents_copy(raw, env, "cursor") is False
    own = repo / ".grok" / "hooks" / "openshard.json"
    own.parent.mkdir(parents=True)
    own.write_text("{}", encoding="utf-8")
    assert client._another_agents_copy(raw, env, "cursor") is True
    assert client._another_agents_copy(raw, {}, "cursor") is False  # the desktop app itself
    assert client._another_agents_copy(raw, env, "grok_build") is False


def test_devins_run_of_a_claude_hook_is_not_a_claude_session():
    env = {"DEVIN_PROJECT_DIR": "/work"}
    assert client._another_agents_copy(b'{"hook_event_name": "Stop"}', env, "claude_code") is True
    assert client._another_agents_copy(b'{"hook_event_name": "Stop", "cwd": "/work"}', env, "claude_code") is False
    assert client._another_agents_copy(b'{"hook_event_name": "Stop"}', {}, "claude_code") is False


def test_an_old_cursor_receipt_keeps_its_name():
    old = {"executor": "cursor_hooks", "capture": {"source": "cursor_hooks"}}
    new = {"executor": "cursor_hooks", "capture": {"source": "cursor_hooks", "agent_name": "Grok Build"}}
    assert derive_shard_identity(old)[0] == "Cursor (external)"
    assert derive_shard_identity(new)[0] == "Grok Build (external)"


@pytest.mark.parametrize("agent", AGENTS)
def test_install_is_repeatable_ignored_by_git_and_fully_undone(agent, repo):
    before = sorted(p for p in repo.rglob("*") if ".git" not in p.parts)
    assert agent_setup.install_agent(agent, repo_root=repo).status == "installed"
    assert agent_setup.install_agent(agent, repo_root=repo).status == "already_installed"
    status = agent_setup.detect_hooks_integration(agent, repo)
    assert status.configured and status.capture_observed is not True
    changed = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True)
    assert changed.stdout.strip() == ""
    assert agent_setup.uninstall_agent(agent, repo_root=repo).status == "removed"
    assert sorted(p for p in repo.rglob("*") if ".git" not in p.parts and p.is_file()) == [p for p in before if p.is_file()]
    assert agent_setup.uninstall_agent(agent, repo_root=repo).status == "not_installed"


@pytest.mark.parametrize(("cwd", "said", "kept"), [
    ("C:\\work\\repo", "/work/repo/a.py", "C:/work/repo/a.py"),
    ("C:\\work\\repo", "a.py", "a.py"),
    ("/work/repo", "/work/repo/a.py", "/work/repo/a.py"),
])
@pytest.mark.parametrize("tool", ["Write", "Read"])
def test_deep_agents_code_paths_on_windows_get_their_drive_back(tool, cwd, said, kept):
    payload = extract_deep_agents_payload({
        "hook_event_name": "PostToolUse", "session_id": "s1", "cwd": cwd, "tool_name": tool,
        "tool_input": {"file_path": said}, "tool_response": {"status": "success"}})
    assert (payload.file_path or payload.read_path) == kept


@pytest.mark.parametrize("agent", ["deep_agents", "devin"])
def test_a_persons_own_hooks_survive(agent, repo):
    path = repo / install.HOOK_FILES[agent].relpath
    mine = {"Stop": [{"hooks": [{"type": "command", "command": "notify-me"}]}]}
    own = mine if agent == "devin" else {"hooks": mine}
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(own), encoding="utf-8")
    install.install_hooks(agent, repo_root=repo)
    assert "notify-me" in path.read_text(encoding="utf-8") and "openshard hooks" in path.read_text(encoding="utf-8")
    install.uninstall_hooks(agent, repo_root=repo)
    assert json.loads(path.read_text(encoding="utf-8")) == own


@pytest.mark.parametrize("agent", ["deep_agents", "devin", "goose"])
def test_a_broken_file_is_left_alone(agent, repo):
    path = repo / install.HOOK_FILES[agent].relpath
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    assert install.install_hooks(agent, repo_root=repo).status == "error"
    assert path.read_text(encoding="utf-8") == "{not json"


def test_someone_elses_pi_extension_is_left_alone(repo):
    path = repo / install.HOOK_FILES["pi"].relpath
    path.parent.mkdir(parents=True)
    path.write_text("export default () => {}", encoding="utf-8")
    assert install.install_hooks("pi", repo_root=repo).status == "skipped_existing"
    assert install.uninstall_hooks("pi", repo_root=repo).status == "not_installed"
    assert path.read_text(encoding="utf-8") == "export default () => {}"


def test_no_event_that_can_stop_or_allow_an_agent_is_installed():
    assert not {s.event for s in install.HOOK_SPECS} & {"PreToolUse", "PermissionRequest", "BeforeShellExecution"}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node to parse the extension")
def test_the_pi_extension_is_valid_javascript(tmp_path):
    path = tmp_path / "openshard.mjs"
    path.write_text(install.PI_EXTENSION, encoding="utf-8")
    subprocess.run(["node", "--check", str(path)], check=True, timeout=30)


def test_devin_install_does_not_claim_live_capture(repo):
    result = CliRunner().invoke(cli, ["capture", "install", "devin", "--repo-path", str(repo), "--defer-service"])
    assert result.exit_code == 0, result.output
    assert "now recorded" not in result.output
    assert "new Devin CLI session" in result.output and "/hooks" in result.output
    assert "cloud" in result.output and "openshard last" in result.output


def test_setup_never_installs_devin_by_itself(repo, monkeypatch):
    monkeypatch.setattr(agent_setup, "detect_agent_cli", lambda agent: (agent == "devin", "/bin/devin"))
    result = agent_setup.setup_detected_agents(repo_root=repo)["devin"]
    assert result.status == "skipped_optin" and not (repo / ".devin").exists()


@pytest.mark.parametrize("name", ["goose", "deep-agents", "pi", "devin"])
def test_the_commands_exist(name):
    assert CliRunner().invoke(cli, ["hooks", name, "--help"]).exit_code == 0
    assert name in CliRunner().invoke(cli, ["capture", "install", "--help"]).output


def test_grok_build_tokens_come_from_its_session_file(tmp_path, monkeypatch):
    """One turn before this Receipt's work and one inside it, in the layout Grok Build 1.0.122 wrote."""
    session = "01a2c4e1-ae7b-78b3-a0f3-b51aab4db3e0"
    folder = tmp_path / ".grok" / "sessions" / "work" / session
    folder.mkdir(parents=True)
    log = folder / "updates.jsonl"
    log.write_text("", encoding="utf-8")

    def turn(ended: str) -> dict:
        used = {"inputTokens": 406, "outputTokens": 40, "cachedReadTokens": 160, "cacheCreationTokens": 0}
        return {"endedAt": ended, "modelUsage": {"grok-4.5": used}}

    turns = [turn("2026-12-30T01:00:00+00:00"), turn("2026-12-30T02:57:34.688330134+00:00")]
    (folder / "usage.json").write_text(json.dumps({"sessionId": session, "turns": turns}), encoding="utf-8")
    monkeypatch.setattr("openshard.adapters.steering_logs.valid_log_path", lambda agent, path, sid: str(path))
    monkeypatch.setattr("openshard.adapters.steering_logs.log_file", lambda agent, path: Path(path))
    buffer = {"session_id": session, "transcript_path": str(log), "started_at": "2026-12-30T02:00:00+00:00"}
    usage = session_usage.read_session_usage("grok_build", buffer)
    assert usage["totals"] == {"input": 246, "output": 40, "cache_read": 160, "cache_creation": 0}
    assert list(usage["by_model"]) == ["grok-4.5"]
    assert session_usage.read_session_usage("grok_build", {**buffer, "session_id": "another"}) is None


@pytest.mark.parametrize(("prompt", "model", "price"), [
    (150_000, "grok-4.7", 0.156),  # 50k new at $2, 100k cached at $0.50 and 1k out at $6 per million
    (200_001, "grok-4.7", None),  # one request may have been over 200k, where every rate doubles
    (150_000, "grok-9", None),
])
def test_grok_price_only_when_no_request_can_be_a_long_one(prompt, model, price):
    row = {"input": prompt - 100_000, "output": 1_000, "cache_read": 100_000}
    assert _transcript_cost({"complete": True, "by_model": {model: row}}) == (price and pytest.approx(price))


def test_droids_next_hook_reports_the_commands_that_failed_once(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    path = _droid_log(
        home, _ran_hook("UserPromptSubmit"), _call("old", "false"), _said("old", "[Process exited with code 1]"),
        _ran_hook("PostToolUse"), _call("a", CHECK), _said("a", f"{SECRET}\n[Process exited with code 1]"),
        _ran_hook("PreToolUse"),  # somebody else's hook, which must not hide the failure before it
        _call("b", "rm x"), _said("b", "The user refused"), _call("c", "true"), _said("c", "ok", error=False),
    )
    sent: list[dict] = []
    monkeypatch.setattr(client, "_run_hook_raw", lambda raw, env, **kw: sent.append(json.loads(raw)) or "forwarded")
    hook = {"hook_event_name": "Stop", "session_id": DROID_ID, "transcript_path": str(path), "cwd": "/w"}
    env = {"OPENSHARD_HOME": str(tmp_path / "openshard")}
    for _ in range(2):  # two hooks that end together see the same transcript
        assert client.run_observing_hook("droid", io.BytesIO(json.dumps(hook).encode()), env=env) == ("forwarded", "{}")
    assert [(d["hook_event_name"], (d.get("tool_input") or {}).get("command"), d.get("exit_code")) for d in sent] == [
        ("PostToolUseFailure", CHECK, 1), ("PostToolUseFailure", "rm x", None), ("Stop", None, None), ("Stop", None, None),
    ]
    assert SECRET not in json.dumps(sent)


def test_droid_reads_only_its_own_transcript(tmp_path, monkeypatch):
    from openshard.adapters.droid import missed_failures

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    path = _droid_log(home, _call("a", "false"), _said("a", "[Process exited with code 1]"))
    elsewhere = tmp_path / path.name
    elsewhere.write_bytes(path.read_bytes())
    hook = {"hook_event_name": "Stop", "session_id": DROID_ID}
    assert len(missed_failures({**hook, "transcript_path": str(path)})) == 1
    assert missed_failures({**hook, "transcript_path": str(elsewhere)}) == []
    assert missed_failures({**hook, "transcript_path": str(path), "session_id": "another"}) == []


def test_a_refused_droid_command_has_no_result():
    refused = {"hook_event_name": "PostToolUseFailure", "session_id": DROID_ID, "tool_name": "Execute",
               "tool_input": {"command": CHECK}, "exit_code": None}
    assert extract_droid_payload(refused).command_outcome == "not_completed"
    said_in_the_middle = {**refused, "hook_event_name": "PostToolUse", "tool_response": "[Process exited with code 0]\nmore"}
    assert extract_droid_payload(said_in_the_middle).command_exit_code is None


def _droid_model(**counts) -> dict:
    return {"inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0, "cacheCreationTokens": 0, "modelCalls": 1, **counts}


@pytest.mark.parametrize(("started", "expected"), [
    ("2026-12-30T11:44:59Z", (64, 10, 40)),
    ("2026-12-30T11:50:00Z", None),  # the session is older than the Receipt, so its totals can't be split
])
def test_droid_tokens_count_only_for_a_session_that_began_in_the_receipt(tmp_path, monkeypatch, started, expected):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    path = _droid_log(tmp_path, _call("a", "true"),
                      usage={"m": _droid_model(inputTokens=64, outputTokens=10, cacheReadTokens=40)})
    usage = session_usage.read_session_usage(
        "droid", {"session_id": DROID_ID, "transcript_path": str(path), "started_at": started})
    got = usage and tuple(usage["totals"][k] for k in ("input", "output", "cache_read"))
    assert got == expected


def test_a_droid_model_with_no_tokens_makes_the_total_incomplete(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    path = _droid_log(tmp_path, _call("a", "true"),
                      usage={"mine": _droid_model(inputTokens=5, outputTokens=5), "factorys": _droid_model()})
    usage = session_usage.read_session_usage("droid", {"session_id": DROID_ID, "transcript_path": str(path)})
    assert usage["complete"] is False


@pytest.mark.parametrize(("usage", "expected"), [
    ({"input_tokens": 100, "cached_tokens": 40, "output_tokens": 10, "total_tokens": 110}, (60, 10, 40)),
    ({"inputTokens": 100, "cachedTokens": 40, "outputTokens": 10, "totalTokens": 150}, (100, 10, 40)),
    ({"input_tokens": 100, "output_tokens": 10}, (100, 10, None)),
    ({"input_tokens": 100, "cached_tokens": 40, "output_tokens": 10}, None),  # inside or beside the input? unknown
    ({}, None),
])
def test_muse_code_cached_tokens_are_never_counted_twice(usage, expected):
    found = extract_muse_code_payload({"hook_event_name": "PostLLMCall", "session_id": "s-1", "request_id": "r", "usage": usage})
    assert (found and (found.tokens_input, found.tokens_output, found.tokens_cache_read)) == expected


def test_metas_own_service_counts_cached_tokens_inside_the_input():
    found = extract_muse_code_payload({
        "hook_event_name": "PostLLMCall", "session_id": "s-1", "request_id": "r", "model_provider": "meta",
        "usage": {"input_tokens": 100, "cached_tokens": 40, "output_tokens": 10}})
    assert (found.tokens_input, found.tokens_output, found.tokens_cache_read) == (60, 10, 40)


def test_a_muse_code_command_that_was_refused_has_no_exit_code():
    found = extract_muse_code_payload({
        "hook_event_name": "PostToolUseFailure", "session_id": "s-1", "tool_name": "bash",
        "tool_input": {"command": CHECK}, "error": "the sandbox could not start"})
    assert found.command == CHECK and found.command_exit_code is None


@pytest.mark.skipif(os.name == "nt", reason="Windows has no read-only bit of this kind and Muse Code no such sandbox there")
def test_a_sandboxs_placeholder_is_not_a_file_the_agent_made(repo):
    (repo / ".envrc").touch(mode=0o444)
    (repo / ".env.example").touch()  # empty, but an ordinary file
    (repo / ".kept").write_text("x", encoding="utf-8")
    (repo / ".kept").chmod(0o444)
    found = _list_untracked_files(repo)
    assert ".envrc" not in found and {".env.example", ".kept"} <= set(found)


def test_each_agent_gets_only_the_events_it_knows(repo):
    for agent, extra, missing in (("droid", None, "PostToolUseFailure"), ("devin", None, "PostToolUseFailure"),
                                  ("muse_code", "PostLLMCall", None)):
        agent_setup.install_agent(agent, repo_root=repo)
        hooks = json.loads((repo / install.HOOK_FILES[agent].relpath).read_text(encoding="utf-8"))
        hooks = hooks.get("hooks", hooks)
        assert (extra is None or extra in hooks) and missing not in hooks
