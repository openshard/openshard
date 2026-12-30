"""Exercise hook reduction, local persistence and sync projection without a live provider."""

import json
import subprocess
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from openshard.adapters import cursor_usage
from openshard.adapters.claude_hooks import handle_hook
from openshard.history.usage_evidence import load_usage_attestations
from openshard.sync.envelope import receipt_payload
from openshard.sync.usage import build_usage_envelope

EVENTS = {
    "claude_code": "SessionStart UserPromptSubmit Stop",
    "codex": "SessionStart UserPromptSubmit Stop",
    "cursor": "sessionStart beforeSubmitPrompt stop sessionEnd",
    "antigravity": "PreInvocation Stop",
    "grok_build": "SessionStart UserPromptSubmit Stop SessionEnd",
    "hermes": "on_session_start pre_llm_call post_api_request on_session_end on_session_finalize",
    "opencode": "session.created chat.message message.updated session.idle session.deleted",
}
COUNTS = {
    "input_tokens": 123,
    "output_tokens": 42,
    "cache_read_input_tokens": 0,
    "cache_creation_input_tokens": 0,
}


def capture(root, agent, *, model=None, effort=None):
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    history = root / ".openshard"
    history.mkdir()
    sid = str(uuid4())
    data = {"session_id": sid, "cwd": str(root)}
    if agent == "cursor":
        data = {"conversation_id": sid, "cwd": str(root), "status": "completed"}
    elif agent == "antigravity":
        data = {"conversationId": sid, "workspacePaths": [str(root)]}
    elif agent == "grok_build":
        data = {"sessionId": sid, "cwd": str(root)}
    elif agent == "opencode":
        data = {"session_id": sid, "worktree": str(root)}

    for event in EVENTS[agent].split():
        payload = {**data, "hook_event_name": event, "event": event}
        if event == "message.updated":
            payload.update(message_id="msg_1", tokens={"input": 123, "output": 42}, cost=0.003)
        elif event == "post_api_request":
            payload.update(extra={"api_request_id": "req_1", "usage": COUNTS})
        elif event == "Stop" and agent in ("claude_code", "codex"):
            folder = ".claude/projects/example" if agent == "claude_code" else ".codex/sessions"
            path = root.parent / folder / f"{sid}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            if agent == "claude_code":
                records = [
                    {
                        "type": "assistant",
                        "timestamp": datetime.now(UTC).isoformat(),
                        "message": {"id": "msg_1", "model": model or "example", "usage": COUNTS},
                    }
                ]
            else:
                usage = {
                    "input_tokens": 123,
                    "output_tokens": 42,
                    "cached_input_tokens": 0,
                    "reasoning_output_tokens": 0,
                    "total_tokens": 165,
                }
                records = [
                    {"type": "session_meta", "payload": {"id": sid}},
                    {
                        "type": "event_msg",
                        "payload": {"type": "token_count", "info": {"total_token_usage": usage}},
                    },
                ]
                if model:
                    records.insert(1, {"type": "turn_context", "payload": {"model": model, "effort": effort}})
            path.write_text(
                "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
            )
            payload["transcript_path"] = str(path)
        outcome = handle_hook(payload, agent=agent, event_override=event)
        assert outcome.action != "error", outcome.detail

    (row,) = (history / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    assert "transcript_path" not in row
    return json.loads(row)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "OPENSHARD_REPO_ROOT"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path / "repo"


@pytest.mark.parametrize("agent", EVENTS)
def test_one_receipt_per_session_preserves_usage(repo, agent):
    entry = capture(repo, agent)
    item = receipt_payload(entry, 1)
    assert item["receipt_id"] == entry["receipt_id"]
    expected = (
        (123, 42) if agent in ("claude_code", "codex", "hermes", "opencode") else (None, None)
    )
    assert (item.get("tokens_input"), item.get("tokens_output")) == expected
    # Grok Build keeps its counts in a session file, and this session has none.
    reason = {"cursor": "agent_does_not_report_usage", "antigravity": "agent_does_not_report_usage",
              "grok_build": "transcript_unavailable"}.get(agent)
    assert item.get("tokens_not_recorded_reason") == reason
    assert reason is None or item.get("cost_not_recorded_reason") == reason
    if agent == "opencode":
        assert item["cost_usd"] == 0.003
        assert item["cost_is_estimate"] is True


def test_cursor_usage_matches_only_the_observed_session(repo, monkeypatch):
    entry = capture(repo, "cursor")
    start, _ = cursor_usage.receipt_window_ms(entry)
    event = {
        "timestamp": start,
        "conversationId": str(uuid4()),
        "isTokenBasedCall": True,
        "tokenUsage": {
            "inputTokens": 123,
            "outputTokens": 42,
            "cacheReadTokens": 0,
            "cacheWriteTokens": 0,
        },
    }
    history = repo / ".openshard"

    def fetch(*args, **kwargs):
        return [{"usageEvents": [event]}], None

    monkeypatch.setattr(cursor_usage, "fetch_usage_events", fetch)
    poll = cursor_usage.auto_reconcile_usage
    env = {cursor_usage.ENV_ADMIN_API_KEY: "fixture"}
    assert not poll(repo, [entry], entry, env={})
    assert poll(repo, [entry], entry, env=env)
    assert not load_usage_attestations(history)
    event["conversationId"] = entry["capture"]["session_id"]
    assert poll(repo, [entry], entry, env=env)
    assert poll(repo, [entry], entry, env=env)
    assert len(load_usage_attestations(history)) == 1
    envelope = build_usage_envelope(entry, load_usage_attestations(history), core_version="test")
    assert envelope and envelope["receipt_id"] == entry["receipt_id"]
    tokens = envelope["usage"]["tokens"]
    assert (tokens["input"], tokens["output"]) == (123, 42)
    assert receipt_payload(entry, 1).get("tokens_input") is None
