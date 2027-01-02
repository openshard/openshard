"""How full the agent's context window was (``adapters/context_window.py``): recorded as the agent reported it, or why not."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import jsonschema
import pytest

from openshard.adapters import codex_turn, context_window, session_usage
from openshard.adapters.claude_hooks import (
    StatusPayload,
    extract_status_payload,
    handle_claude_hook,
    handle_hook,
)
from openshard.history.context_window import context_window_block, percent_full
from openshard.history.receipt_card import build_card, plain_text
from openshard.history.shard_contract import build_shard_receipt
from openshard.sync.envelope import build_envelope, rejected_optional_key

SID = "7f1e2d3c-4b5a-4697-8877-665544332211"
SCHEMA = json.loads((Path(__file__).parent / "fixtures/platform/receipt-sync-envelope.v1.json").read_text("utf-8"))


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    root = tmp_path / "repo"
    root.mkdir()
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args], cwd=root, check=True)
    return root


class Session:
    """A Claude Code session: the transcript it writes and the hooks it sends."""

    def __init__(self, repo: Path, tmp_path: Path) -> None:
        self.repo, self.path = repo, tmp_path / "claude" / "projects" / "p" / f"{SID}.jsonl"
        self.path.parent.mkdir(parents=True)

    def _write(self, record: dict, path: Path | None = None) -> None:
        from openshard.adapters.claude_hooks import _now

        with (path or self.path).open("a", encoding="utf-8") as f:
            f.write(json.dumps({"timestamp": _now(), "sessionId": SID, **record}) + "\n")

    def reply(self, mid: str, fresh: int, read: int = 0, wrote: int = 0, *, path: Path | None = None, **more) -> None:
        self._write({"type": "assistant", **more, "message": {
            "id": mid, "role": "assistant", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "ok"}],
            "usage": {"input_tokens": fresh, "output_tokens": 9, "cache_read_input_tokens": read,
                      "cache_creation_input_tokens": wrote}}}, path)

    def compacted(self) -> None:
        self._write({"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "auto", "preTokens": 9}})

    def hook(self, event: str, *, size: int | None = 1_000_000, **fields) -> None:
        window = {} if size is None else {"context_window": {"context_window_size": size}}
        handle_claude_hook({"session_id": SID, "transcript_path": str(self.path), "cwd": str(self.repo),
                            "hook_event_name": event, **window, **fields}, env={"CLAUDE_PROJECT_DIR": str(self.repo)})

    def edit(self, name: str, **fields) -> None:
        (self.repo / name).write_text("x\n", encoding="utf-8")
        self.hook("PostToolUse", tool_name="Write", tool_input={"file_path": str(self.repo / name)}, **fields)

    def records(self) -> list[dict]:
        return [json.loads(line) for line in (self.repo / ".openshard" / "runs.jsonl").read_text("utf-8").splitlines()]


@pytest.fixture
def session(repo, tmp_path) -> Session:
    return Session(repo, tmp_path)


def _sent(record: dict) -> dict:
    envelope = build_envelope(record, 0, core_version="0.0.0-test")
    jsonschema.validate(envelope, SCHEMA)
    return envelope["receipt"]["context_window"]


def _card(record: dict) -> str:
    return plain_text(build_card(build_shard_receipt(record, index=0)))


class TestClaudeCode:
    def test_first_last_and_fullest_request_of_the_lead_agent(self, session):
        session.hook("UserPromptSubmit", prompt="add a file", size=None)
        session.reply("m1", 10, 100_000, 20_000)
        session.reply("m1", 10, 100_000, 20_000)  # one streamed reply is several lines
        session.reply("side", 900_000, isSidechain=True)
        helper = session.path.with_suffix("") / "subagents" / "agent-1.jsonl"
        helper.parent.mkdir(parents=True)
        session.reply("h1", 800_000, path=helper)
        session.edit("a.py", size=200_000, agent_id="a1")  # a sub-agent's hook gives the sub-agent's window
        session.edit("b.py")
        session.reply("m2", 10, 600_000, 40_000)
        session.compacted()
        session.reply("m3", 10, 50_000, 5_000)
        session.hook("Stop")
        record = session.records()[-1]
        assert _sent(record) == {
            "version": 1, "evidence": "agent_reported", "tokens": 55_010, "start_tokens": 120_010, "peak_tokens": 640_010,
            "requests": 3, "source": "claude_transcript", "compactions": 1, "window_tokens": 1_000_000,
            "window_source": "claude_hook", "made_of": {"already_there": 55_010}}  # a summary started it again
        assert "context window: 6% full at the last request (55,010 of 1,000,000 tokens)" in _card(record)

    def test_each_turn_has_its_own_readings(self, session):
        for turn, (first, last) in enumerate(((1_000, 2_000), (3_000, 4_000))):
            session.hook("UserPromptSubmit", prompt=f"turn {turn}", prompt_id=f"p{turn}")
            session.reply(f"a{turn}", first)
            session.edit(f"f{turn}.py")
            session.reply(f"b{turn}", last)
            session.hook("Stop")
        found = [(b["start_tokens"], b["tokens"], b["requests"]) for b in map(context_window_block, session.records())]
        assert found[-1] in ((3_000, 4_000, 2), (1_000, 4_000, 4))  # one Receipt per turn, or one for the session
        if len(found) == 2:
            assert found[0] == (1_000, 2_000, 2)

    def test_an_older_claude_code_gives_tokens_and_says_the_size_is_unknown(self, session):
        session.hook("UserPromptSubmit", prompt="add a file", size=None)
        session.reply("m1", 500)
        session.edit("a.py", size=None)
        session.hook("Stop", size=None)
        block = _sent(session.records()[-1])
        assert block["tokens"] == 500 and block["compactions"] == 0
        assert block["window_not_recorded_reason"] == "window_size_not_seen" and "window_tokens" not in block
        assert "context window: 500 tokens at the last request" in _card(session.records()[-1])

    def test_no_reply_gives_a_reason_and_no_number(self, session):
        session.hook("UserPromptSubmit", prompt="add a file")
        session.edit("a.py")
        session.hook("Stop")
        block = _sent(session.records()[-1])
        assert "tokens" not in block and block["not_recorded_reason"] and "context window" not in _card(session.records()[-1])

    def test_the_status_line_gives_the_size_and_survives_the_queue(self):
        payload = extract_status_payload({"session_id": SID, "context_window": {"context_window_size": 200_000}})
        assert payload is not None and payload.window_size == 200_000
        again = StatusPayload.from_dict(payload.to_dict())
        assert again is not None and again.window_size == 200_000


class TestOtherAgents:
    def test_codex_reads_the_main_file_only_with_its_own_size(self, tmp_path):
        def write(name: str, ident: str, rows: list[tuple[str, dict]]) -> Path:
            path = tmp_path / name
            lines = [("session_meta", {"id": ident, "session_id": SID, "model_provider": "openai"}), *rows]
            path.write_text("".join(json.dumps({"timestamp": f"2026-12-23T10:00:{i:02d}Z", "type": kind, "payload": p}) + "\n"
                                    for i, (kind, p) in enumerate(lines)), encoding="utf-8")
            return path

        def ask(ident: str, total: int) -> tuple[str, dict]:
            return "token_usage_record", {"turn_id": "t1", "root_turn_id": "t1", "response_id": ident, "model": "gpt-6.2-sol",
                                          "usage": {"input_tokens": total, "cached_input_tokens": 400, "output_tokens": 5}}

        def began(turn: str, size: int) -> tuple[str, dict]:
            return "event_msg", {"type": "task_started", "turn_id": turn, "model_context_window": size}

        main = write("rollout-1.jsonl", SID, [began("t0", 9), began("t1", 380_000), ask("a", 50_000), ask("b", 90_000)])
        write("rollout-2.jsonl", "helper", [began("t1", 7), ask("c", 300_000)])
        reading = codex_turn.read_turns(main, SID, {"codex_turns": ["t1"]})
        assert reading is not None and reading["usage"]["messages"] == 3
        block = context_window.stamp({}, "codex", reading["usage"], None)["context_window"]
        assert (block["start_tokens"], block["tokens"], block["requests"]) == (50_000, 90_000, 2)
        assert (block["window_tokens"], block["window_source"]) == (380_000, "codex_session_file")
        assert "compactions" not in block and "window_changed" not in block

    def test_opencode_adds_cached_tokens_and_ignores_a_reply_sent_again(self, repo):
        def send(event: str, **fields) -> None:
            document = {"agent": "opencode", "event": event, "session_id": "ses_1", "directory": str(repo), "worktree": str(repo)}
            handle_hook({**document, **fields}, env={}, agent="opencode")

        def reply(mid: str, count: int) -> None:
            send("message.updated", message_id=mid, provider_id="anthropic", model_id="claude-sonnet-4-5", cost=0.1,
                 tokens={"input": count, "output": 5, "reasoning": 0, "cache": {"read": 10, "write": 5}})

        send("session.created", parent_id=None)
        send("chat.message", prompt="add a file", provider_id="anthropic", model_id="claude-sonnet-4-5")
        (repo / "a.py").write_text("x\n", encoding="utf-8")
        send("tool.execute.after", tool="write", file_path=str(repo / "a.py"))
        for mid, count in (("m1", 100), ("m1", 1_000), ("m2", 2_000), ("m1", 1_000)):
            reply(mid, count)
        send("session.idle")
        send("session.deleted")
        record = json.loads((repo / ".openshard" / "runs.jsonl").read_text("utf-8").splitlines()[-1])
        block = _sent(record)
        assert (block["start_tokens"], block["tokens"], block["requests"]) == (1_015, 2_015, 2)
        assert block["window_not_recorded_reason"] == "agent_does_not_report_window_size"

    def test_goose_reads_its_calls(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GOOSE_PATH_ROOT", str(tmp_path))
        path = tmp_path / "data" / "sessions" / "sessions.db"
        path.parent.mkdir(parents=True)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE sessions (id TEXT, provider_name TEXT)")
            db.execute("CREATE TABLE usage_ledger (id INTEGER PRIMARY KEY, session_id TEXT, created_timestamp INTEGER, model TEXT, "
                       "input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, cost REAL)")
            db.execute("INSERT INTO sessions VALUES ('g', 'openai')")
            db.executemany("INSERT INTO usage_ledger (session_id, created_timestamp, model, input_tokens, output_tokens, cache_read_tokens) "
                           "VALUES ('g', ?, 'm', ?, 5, 40)", [(900, 9_999), (1000, 100), (1001, 300), (1002, 200)])
        usage = session_usage.read_session_usage("goose", {"session_id": "g", "started_at": "1970-01-01T00:16:40+00:00"})
        block = context_window.stamp({}, "goose", usage, None)["context_window"]
        assert (block["start_tokens"], block["tokens"], block["peak_tokens"], block["requests"]) == (100, 200, 300, 3)

    @pytest.mark.parametrize(("agent", "usage", "why", "reason"), [
        ("droid", {"totals": {}}, None, "agent_reports_totals_only"),
        ("hermes", None, None, "cached_tokens_not_separable"),
        ("cursor", None, "agent_does_not_report_usage", "agent_does_not_report_usage"),
        ("codex", {"totals": {}}, None, "requests_not_read_separately"),
        ("claude_code", None, None, "no_request_seen"),
    ])
    def test_a_missing_reading_says_why(self, agent, usage, why, reason):
        entry = {"capture": context_window.stamp({}, agent, usage, why)}
        block = context_window_block(entry)
        assert block is not None and block["not_recorded_reason"] == reason and "tokens" not in block


class TestBlock:
    def test_a_rebuilt_buffer_keeps_what_the_record_held(self):
        buf: dict = {}
        context_window.note_size(buf, 200_000, "claude_hook")
        context_window.note_size(buf, 1_000_000, "claude_hook")  # the model was switched
        usage = {"context": {"start": 10, "last": 20, "peak": 30, "requests": 3, "compactions": 2}}
        capture = context_window.stamp(buf, "claude_code", usage, None)
        assert capture["context_window"]["window_changed"] is True
        assert context_window.stamp(context_window.restored(capture), "claude_code", None, None) == capture

    def test_a_size_smaller_than_what_was_used_is_not_shown(self):
        buf: dict = {}
        context_window.note_size(buf, 200_000, "claude_status_line")
        usage = {"context": {"start": 1, "last": 250_000, "peak": 250_000, "requests": 2}}
        block = context_window.stamp(buf, "claude_code", usage, None)["context_window"]
        assert block["window_not_recorded_reason"] == "window_size_smaller_than_use" and percent_full(block) is None

    @pytest.mark.parametrize("capture", [None, {}, {"context_window": "x"}, {"context_window": {"version": 2}}])
    def test_an_older_record_has_no_block(self, capture):
        assert context_window_block({"capture": capture}) is None

    def test_an_app_that_predates_it_still_takes_the_receipt(self):
        class Refused:
            kind, code = "rejected", "invalid_payload"
            details = [{"path": "receipt", "message": 'Unrecognized key: "context_window"'}]

        assert rejected_optional_key(Refused(), {"context_window": {}}) == "context_window"
